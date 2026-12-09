import asyncio
import contextlib
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

import httpx2
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import escape
from sqlalchemy import Connection
from sqlalchemy.exc import OperationalError
from starlette.concurrency import run_in_threadpool

from notibondi.arrival_rows import group_rows
from notibondi.config import END_MAX_WALK_M, MAX_WALK_M, get_settings
from notibondi.db import Conn, DbEngine, database_ok, db_error_reason, get_engine
from notibondi.fixtures import load_fixtures
from notibondi.geocode import GeocodeBusy, GeocodeError, Geocoder, Place
from notibondi.line_colors import chip_class, number_chips
from notibondi.planner import plan, stop_place, stops_near
from notibondi.realtime import (
    line_number,
    load_directions_by_stop,
    load_lines_by_stop,
    load_overrides,
    load_route_names,
    merge_arrivals,
    save_route_names,
    unknown_overrides,
)
from notibondi.routes import (
    LINE_NAME,
    LINE_NAME_PATTERN,
    BusOnRoute,
    Direction,
    Route,
    get_route,
    headway_minutes,
    line_groups,
    on_path,
    place_buses,
    recent_departures,
    route_directions,
    route_exists,
    route_geojson,
    route_headsigns,
    search_routes,
    trip_ends,
)
from notibondi.schedules import (
    BUENOS_AIRES,
    Arrival,
    next_arrivals,
    now,
    service_for,
)
from notibondi.static_url import StaticUrl
from notibondi.stops import (
    MAX_FAVORITE_LINES,
    MAX_FAVORITE_STOPS,
    MAX_RADIUS_M,
    MAX_SEARCH_LIMIT,
    FavoriteStop,
    NearbyStop,
    Stop,
    favorite_lines,
    favorite_stops,
    find_farther_line_stops,
    find_nearby_stops,
    search_stops,
    stop_exists,
    stop_line_paths,
    stop_line_shapes,
    stop_lines,
)
from notibondi.tiles import TILES_DIR, TILES_PREFIX, OptionalStaticFiles, TilesUrl
from notibondi.trips import (
    TripOption,
    arrival_min,
    arrive_at,
    bus_paths,
    distance_m,
    first_bus,
    option_geojson,
)
from notibondi.walk import leave_in, walk_minutes
from notibondi.worker import (
    Health,
    LiveFeed,
    feed_health,
    refresh_forever,
    refresh_route_names_forever,
    refresh_vehicles_forever,
    vehicles_geojson,
)

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
)
# httpx2 logs every request URL at INFO, and the GCBA URL carries the secret
logging.getLogger("httpx2").setLevel(logging.WARNING)


class DropQueryString(logging.Filter):
    """Log the path of each request without its query string.

    The query carries where the user is (lat, lon) or the address they
    typed (q): one access log line per search would be a record of where
    each person goes. The path is enough to see traffic and errors."""

    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn's args: client, method, path with query, HTTP version, status
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, path, version, status = record.args
            record.args = (client, method, str(path).partition("?")[0], version, status)
        return True


logging.getLogger("uvicorn.access").addFilter(DropQueryString())


def save_names(names: dict[str, str]) -> None:
    with get_engine().begin() as conn:
        save_route_names(conn, names)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        with get_engine().connect() as conn:
            lines_by_stop = load_lines_by_stop(conn)
            directions_by_stop = load_directions_by_stop(conn)
            route_names = load_route_names(conn)
    except OperationalError as e:
        # One clear line, then fail the startup (uvicorn exits with 3, and
        # systemd retries). "from None" drops the driver's chain of
        # exceptions, ~100 lines that only repeat this one
        logging.getLogger(__name__).error(
            "can't read the stops from the database: %s", db_error_reason(e)
        )
        raise RuntimeError("database unreachable at startup") from None
    overrides = load_overrides()
    static_lines = {line for lines in lines_by_stop.values() for line in lines}
    if skipped := unknown_overrides(overrides, static_lines):
        logging.getLogger(__name__).warning(
            "route_overrides.csv: %d rows with a line the GTFS doesn't have: %s",
            len(skipped),
            ", ".join(sorted(skipped)),
        )
    app.state.live = LiveFeed(route_names=route_names, overrides=overrides)
    async with httpx2.AsyncClient(timeout=30) as client:
        settings = get_settings()
        tasks = []
        if settings.live_feeds == "gcba":
            # Separate tasks, so a slow download never delays the others
            tasks = [
                asyncio.create_task(
                    refresh_forever(
                        app.state.live,
                        client,
                        settings,
                        lines_by_stop,
                        directions_by_stop,
                    )
                ),
                asyncio.create_task(
                    refresh_vehicles_forever(app.state.live, client, settings)
                ),
                asyncio.create_task(
                    refresh_route_names_forever(
                        app.state.live, client, settings, save_names
                    )
                ),
            ]
        elif settings.live_feeds == "fixtures":
            load_fixtures(app.state.live, lines_by_stop, directions_by_stop)
        # Not tied to LIVE_FEEDS: that setting is about the GCBA
        app.state.geocoder = Geocoder(client, settings)
        yield
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task


def docs_urls(enabled: bool) -> dict[str, None]:
    """FastAPI's defaults when enabled; otherwise no docs routes at all."""
    if enabled:
        return {}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


# Read at import, not in lifespan: FastAPI adds the docs routes when it's built
app = FastAPI(lifespan=lifespan, **docs_urls(get_settings().api_docs))

BASE_DIR = Path(__file__).parent

Lat = Annotated[float, Query(ge=-90, le=90)]
Lon = Annotated[float, Query(ge=-180, le=180)]
Radius = Annotated[int, Query(gt=0, le=MAX_RADIUS_M)]
DistanceM = Annotated[int | None, Query(ge=0, le=MAX_RADIUS_M)]

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
# The Protomaps file, if data/tiles has one. Not under /static/: the service
# worker caches /static/, and the Cache API can't keep Range (206) answers.
# Without the folder the app starts the same (the maps then use OpenFreeMap)
# and /tiles/ is a 404
tiles_files = OptionalStaticFiles(TILES_DIR)
app.mount(TILES_PREFIX, tiles_files, name="tiles")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
# Every static file with ?v=<hash of its content>, so a deploy is never stale
templates.env.globals["static_url"] = StaticUrl(BASE_DIR / "static")
templates.env.globals["tiles_url"] = TilesUrl(TILES_DIR)
# The arrivals only take a distance up to this ("Salí en" is for walking)
templates.env.globals["MAX_RADIUS_M"] = MAX_RADIUS_M
templates.env.globals["MAX_FAVORITE_STOPS"] = MAX_FAVORITE_STOPS
templates.env.globals["MAX_FAVORITE_LINES"] = MAX_FAVORITE_LINES
# A line's chip: the same color for its number everywhere (line_colors.py)
templates.env.globals["chip_class"] = chip_class
templates.env.globals["number_chips"] = number_chips


# async, like get_geocoder: a sync dependency runs in a thread, and /health
# must answer even when they're all busy
async def get_live(request: Request) -> LiveFeed:
    return request.app.state.live


Live = Annotated[LiveFeed, Depends(get_live)]


async def get_geocoder(request: Request) -> Geocoder:
    return request.app.state.geocoder


GeocoderDep = Annotated[Geocoder, Depends(get_geocoder)]


def arrivals_for(
    conn: Connection,
    live: LiveFeed,
    stop_id: str,
    at: datetime,
    line: str | None = None,
) -> list[Arrival]:
    """Live arrivals mixed with the schedule, or only the schedule if the
    feed is degraded (no good download yet, or older than 5 minutes). Of
    every line, or only of `line`."""
    scheduled = next_arrivals(conn, stop_id, at, line)
    if feed_health(live).status == "degraded":
        return scheduled
    # With a line (152A), also the buses of its number of unknown branch
    # ("152"): one of them may be a 152A
    live_arrivals = [
        a
        for a in live.index.get(stop_id, [])
        if line is None
        or a.line == line
        or (not a.branch_known and a.line == line_number(line))
    ]
    return merge_arrivals(live_arrivals, scheduled, at)


def query_string(**params) -> str:
    """ "?a=1&b=2" from the params that aren't None, or "" if none is."""
    kept = {k: v for k, v in params.items() if v is not None}
    return "?" + urlencode(kept) if kept else ""


templates.env.globals["query_string"] = query_string


# async: it doesn't touch the database, so it answers in the event loop even
# when every thread is waiting for a connection
# Longer than a healthy SELECT 1 (ms), shorter than the pool's wait for a
# free connection (POOL_TIMEOUT_S), so /health answers fast either way
HEALTH_DB_TIMEOUT_S = 2


async def database_status(engine: DbEngine) -> str:
    """In asyncio's own threads, not the ones the sync routes use: /health
    must answer even when those are all busy."""
    try:
        ok = await asyncio.wait_for(
            asyncio.to_thread(database_ok, engine), HEALTH_DB_TIMEOUT_S
        )
    except TimeoutError:
        ok = False
    return "ok" if ok else "down"


@app.get(
    "/health",
    response_model=Health,
    responses={503: {"model": Health, "description": "No database"}},
)
async def health(live: Live, engine: DbEngine, response: Response) -> Health:
    """200 while the app can answer (even without live data: degraded), 503
    without a database, so a load balancer or a monitor stops trusting it."""
    result = feed_health(live)
    result.version = get_settings().git_sha
    result.database = await database_status(engine)
    if result.database == "down":
        result.status = "down"
        response.status_code = 503
    return result


@app.exception_handler(OperationalError)
async def database_unavailable(request: Request, exc: OperationalError) -> JSONResponse:
    """Postgres stopped, unreachable, or a query past statement_timeout.
    503 tells the client it's temporary (500 means a bug), and the log gets
    one line instead of a traceback per request."""
    logging.getLogger(__name__).warning(
        "database unavailable: %s %s: %s",
        request.method,
        request.url.path,
        db_error_reason(exc),
    )
    return JSONResponse(
        {"detail": "Database unavailable"},
        status_code=503,
        headers={"Retry-After": "10"},
    )


@app.get("/api/v1/stops/nearby", response_model=list[NearbyStop])
def nearby_stops(
    lat: Lat,
    lon: Lon,
    conn: Conn,
    radius: Radius = 400,
):
    return find_nearby_stops(conn, lat, lon, radius)


# The browser checks /sw.js for a new version: no-cache, so it always asks
# (it can still get a 304), and no ?v=, because its URL must never change
NO_CACHE = {"Cache-Control": "no-cache"}


@app.get("/sw.js", include_in_schema=False)
def service_worker() -> FileResponse:
    """At the root, not under /static/: a service worker only controls the
    URLs under its own folder."""
    return FileResponse(
        BASE_DIR / "static" / "sw.js", media_type="text/javascript", headers=NO_CACHE
    )


@app.get("/offline", response_class=HTMLResponse, include_in_schema=False)
def offline(request: Request):
    """Saved by the service worker on install, shown when a page can't load."""
    return templates.TemplateResponse(request, "offline.html", headers=NO_CACHE)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index(request: Request):
    return templates.TemplateResponse(request, "index.html")


@app.get("/stops", response_class=HTMLResponse, include_in_schema=False)
def stops_page(request: Request):
    return templates.TemplateResponse(request, "stops.html")


def stop_or_404(conn: Connection, stop_id: str) -> FavoriteStop:
    """A stop with its lines and position, as a favorite has them."""
    found = favorite_stops(conn, [stop_id])
    if not found:
        raise HTTPException(status_code=404, detail="Stop not found")
    return found[0]


# An optional line name in a query string: only letters and digits
MaybeLine = Annotated[str | None, Query(pattern=LINE_NAME_PATTERN)]


@app.get("/stops/{stop_id}", response_class=HTMLResponse, include_in_schema=False)
def stop_page(request: Request, conn: Conn, stop_id: str, line: MaybeLine = None):
    """A stop's own address: the stops page with the stop's panel open, as
    it looks after tapping "Ver parada" there (ui.js). With ?line, only that
    line's arrivals, as after tapping the stop on the line's map."""
    return templates.TemplateResponse(
        request,
        "stops.html",
        {"detail_stop": stop_or_404(conn, stop_id), "distance_m": None, "line": line},
    )


@app.get(
    "/partials/stops/{stop_id}/detail",
    response_class=HTMLResponse,
    include_in_schema=False,
)
def stop_detail_partial(
    request: Request,
    conn: Conn,
    stop_id: str,
    distance_m: DistanceM = None,
    line: MaybeLine = None,
):
    """The panel of a stop, over the page you were on (ui.js opens it).
    With ?line (a stop tapped on a line's map), only that line's arrivals."""
    return templates.TemplateResponse(
        request,
        "partials/stop_detail.html",
        {
            "detail_stop": stop_or_404(conn, stop_id),
            "distance_m": distance_m,
            "line": line,
        },
    )


def stops_around(
    conn, lat: float, lon: float, radius: int
) -> tuple[list[NearbyStop], int | None]:
    """The stops within radius, then the nearest stop of each line that has
    none within radius, and where those farther ones start (None: none)."""
    near = find_nearby_stops(conn, lat, lon, radius)
    farther = find_farther_line_stops(conn, lat, lon, radius)
    return near + farther, (len(near) if farther else None)


# The page always asks for 400 m. Up to MAX_RADIUS_M, one request downtown
# gave ~1 MB of HTML: a cheap way to spend the server's bandwidth
PAGE_RADIUS_M = 400
PageRadius = Annotated[int, Query(gt=0, le=PAGE_RADIUS_M)]


@app.get("/partials/stops/nearby", response_class=HTMLResponse, include_in_schema=False)
def nearby_stops_partial(
    request: Request, lat: Lat, lon: Lon, conn: Conn, radius: PageRadius = PAGE_RADIUS_M
):
    stops, first_farther = stops_around(conn, lat, lon, radius)
    return templates.TemplateResponse(
        request,
        "partials/stops.html",
        {
            "stops": stops,
            "first_farther": first_farther,
            "origin": (lat, lon),
            "lines_show_buses": True,
            "empty_message": "No hay paradas cerca.",
        },
    )


OptLat = Annotated[float | None, Query(ge=-90, le=90)]
OptLon = Annotated[float | None, Query(ge=-180, le=180)]
# The home page shows the nearest one; /favorites, with ?all=true, all of them
ShowAll = Annotated[bool, Query(alias="all")]
# A favorite line as the browser keeps it: the line and its direction_id
FAVORITE_LINE = re.compile(r"[0-9A-Za-z]{1,10}:[01]")


@app.get(
    "/partials/stops/favorite", response_class=HTMLResponse, include_in_schema=False
)
def favorite_stop_partial(
    request: Request,
    conn: Conn,
    ids: Annotated[list[str], Query()],
    lat: OptLat = None,
    lon: OptLon = None,
    show_all: ShowAll = False,
):
    """The favorite stops. On the home page, the nearest one, or the user's
    first one when the browser doesn't say where the user is. With ?all
    (/favorites), all of them in the user's order, to move them around."""
    if len(ids) > MAX_FAVORITE_STOPS or any(len(i) > 50 for i in ids):
        raise HTTPException(status_code=422, detail="Too many or too long ids")
    stops = favorite_stops(conn, ids, lat, lon, by_distance=not show_all)
    note = None
    if not show_all:
        stops = stops[:1]
        if stops and stops[0].distance_m is None:
            note = "Tu primera favorita: no sabemos dónde estás."
    return templates.TemplateResponse(
        request,
        "partials/stops.html",
        {
            "stops": stops,
            "note": note,
            "reorder": show_all,
            "empty_message": "Tus paradas favoritas ya no existen.",
        },
    )


@app.get(
    "/partials/lines/favorite", response_class=HTMLResponse, include_in_schema=False
)
def favorite_lines_partial(
    request: Request,
    conn: Conn,
    lines: Annotated[list[str], Query()],
    lat: OptLat = None,
    lon: OptLon = None,
    show_all: ShowAll = False,
):
    """The favorite lines ("108A:1"), each with its stop nearest to the
    user. Ordered like favorite_stop_partial."""
    if len(lines) > MAX_FAVORITE_LINES or not all(
        FAVORITE_LINE.fullmatch(f) for f in lines
    ):
        raise HTTPException(status_code=422, detail="Too many or malformed lines")
    pairs = [
        (line, int(direction)) for line, direction in (f.split(":") for f in lines)
    ]
    favorites = favorite_lines(conn, pairs, lat, lon, by_distance=not show_all)
    if not show_all:
        favorites = favorites[:1]
    note = None
    if favorites and lat is None:
        note = "No sabemos dónde estás, así que no podemos buscar la parada más cerca."
    return templates.TemplateResponse(
        request,
        "partials/favorite_lines.html",
        {
            "favorites": favorites,
            "note": note,
            "reorder": show_all,
            "empty_message": "Tus líneas favoritas ya no existen.",
        },
    )


@app.get("/favorites", response_class=HTMLResponse, include_in_schema=False)
def favorites_page(request: Request):
    return templates.TemplateResponse(request, "favorites.html")


Q = Annotated[str, Query(min_length=2, max_length=100)]
Limit = Annotated[int, Query(gt=0, le=MAX_SEARCH_LIMIT)]


@app.get("/api/v1/stops/search", response_model=list[Stop])
def search_stops_api(q: Q, conn: Conn, limit: Limit = 20):
    return search_stops(conn, q, limit)


@app.get("/partials/stops/search", response_class=HTMLResponse, include_in_schema=False)
def search_stops_partial(
    request: Request, conn: Conn, q: Annotated[str, Query(max_length=100)] = ""
):
    q = q.strip()
    if len(q) < 2:
        return HTMLResponse("")
    stops = search_stops(conn, q, 20)
    return templates.TemplateResponse(
        request,
        "partials/stops.html",
        {"stops": stops, "empty_message": "No se encontraron paradas con ese nombre."},
    )


def message(text: str) -> HTMLResponse:
    # 200, not 4xx/5xx: htmx only swaps 2xx, and these are answers, not crashes
    return HTMLResponse(f'<p class="error" role="alert">{escape(text)}</p>')


async def geocode(
    geocoder: Geocoder, q: str, not_found: str = "No encontramos esa dirección."
) -> Place | HTMLResponse:
    """The place of an address, or the message to show instead."""
    try:
        place = await geocoder.search(q)
    except GeocodeBusy as e:
        # Expected under a flood: one line, not a traceback per request
        logging.getLogger(__name__).warning("geocode busy, search refused: %s", e)
        return message("No pudimos buscar la dirección. Probá de nuevo en un rato.")
    except GeocodeError:
        logging.getLogger(__name__).warning("geocode failed", exc_info=True)
        return message("No pudimos buscar la dirección. Probá de nuevo en un rato.")
    if place is None:
        return message(
            f"{not_found} Probá con calle y altura, por ejemplo Triunvirato 3424."
        )
    return place


@app.get(
    "/partials/stops/address", response_class=HTMLResponse, include_in_schema=False
)
async def address_stops_partial(
    request: Request,
    engine: DbEngine,
    geocoder: GeocoderDep,
    q: Annotated[str, Query(max_length=200)] = "",
):
    """The stops near an address, as if it were the user's location.

    It takes the engine, not a Conn: the search can wait seconds in line for
    Nominatim, and a connection held all that time by each waiting request
    would run the pool dry for every other page."""
    q = q.strip()
    if len(q) < 3:
        return message("Escribí una dirección, por ejemplo Triunvirato 3424.")
    place = await geocode(geocoder, q)
    if isinstance(place, HTMLResponse):
        return place

    def stops_near_place():
        with engine.connect() as conn:
            return stops_around(conn, place.lat, place.lon, 400)

    # A sync query from an async route: in a thread, so it doesn't block the loop
    stops, first_farther = await run_in_threadpool(stops_near_place)
    return templates.TemplateResponse(
        request,
        "partials/stops.html",
        {
            "stops": stops,
            "first_farther": first_farther,
            "place": place.label,
            "origin": (place.lat, place.lon),
            "lines_show_buses": True,
            "empty_message": "No hay paradas cerca de esa dirección.",
        },
    )


def current_time() -> datetime:
    return now()


Now = Annotated[datetime, Depends(current_time)]


@app.get("/api/v1/stops/{stop_id}/arrivals", response_model=list[Arrival])
def stop_arrivals(stop_id: str, conn: Conn, live: Live, at: Now):
    if not stop_exists(conn, stop_id):
        raise HTTPException(status_code=404, detail="Stop not found")
    return arrivals_for(conn, live, stop_id, at)


@app.get(
    "/partials/stops/{stop_id}/arrivals",
    response_class=HTMLResponse,
    include_in_schema=False,
)
def stop_arrivals_partial(
    request: Request,
    stop_id: str,
    conn: Conn,
    live: Live,
    at: Now,
    distance_m: DistanceM = None,
    line: MaybeLine = None,
):
    """The arrivals of a stop; with ?line, only that line's (a favorite line
    on the home page)."""
    if not stop_exists(conn, stop_id):
        raise HTTPException(status_code=404, detail="Stop not found")
    arrivals = arrivals_for(conn, live, stop_id, at, line)
    # Without a distance (search by name) there's nothing to walk from
    walk = walk_minutes(distance_m) if distance_m is not None else None
    rows = group_rows(
        [(a, leave_in(a.minutes, walk) if walk is not None else None) for a in arrivals]
    )
    return templates.TemplateResponse(
        request,
        "partials/arrivals.html",
        {"stop_id": stop_id, "distance_m": distance_m, "line": line, "rows": rows},
    )


# The home page (home.js)


@dataclass
class Shortcut:
    """A favorite stop on the home page: a card with its next bus."""

    stop: FavoriteStop
    next: Arrival | None


@app.get(
    "/partials/home/shortcuts", response_class=HTMLResponse, include_in_schema=False
)
def shortcuts_partial(
    request: Request,
    conn: Conn,
    live: Live,
    at: Now,
    ids: Annotated[list[str], Query()],
):
    """The favorite stops as cards ("Casa", "Laburo"), in the user's order,
    each with its next bus. The names stay in the browser: home.js puts
    them in, here each card has the stop's name."""
    if len(ids) > MAX_FAVORITE_STOPS or any(len(i) > 50 for i in ids):
        raise HTTPException(status_code=422, detail="Too many or too long ids")
    shortcuts = []
    for stop in favorite_stops(conn, ids, by_distance=False):
        arrivals = arrivals_for(conn, live, stop.stop_id, at)
        first = min(arrivals, key=lambda a: a.minutes, default=None)
        shortcuts.append(Shortcut(stop, first))
    return templates.TemplateResponse(
        request, "partials/shortcuts.html", {"shortcuts": shortcuts}
    )


@app.get(
    "/partials/stops/closest", response_class=HTMLResponse, include_in_schema=False
)
def closest_stop_partial(request: Request, conn: Conn, lat: Lat, lon: Lon):
    """The stop nearest to the user, for "Cerca tuyo" on the home page;
    home.js opens its arrivals."""
    stops = find_nearby_stops(conn, lat, lon, PAGE_RADIUS_M)[:1]
    return templates.TemplateResponse(
        request,
        "partials/stops.html",
        {
            "stops": stops,
            "empty_message": f"No hay paradas a menos de {PAGE_RADIUS_M} m.",
        },
    )


@app.get("/api/v1/stops/{stop_id}/vehicles")
def stop_vehicles_api(
    stop_id: str,
    conn: Conn,
    live: Live,
    line: Annotated[str | None, Query(max_length=10)] = None,
):
    """The live buses of one line that stops here (the one tapped on the
    stops page), or of every line without ?line. With ?line, only the ones
    going the way this stop is: coming to it, or already past it. Only
    the ones on the line's path (on_path)."""
    lines = stop_lines(conn, stop_id)
    if lines is None:
        raise HTTPException(status_code=404, detail="Stop not found")
    if line is not None:
        if line not in lines:
            raise HTTPException(status_code=404, detail="Line doesn't stop here")
        lines = [line]
    # Each live route_id goes one way: the ones with arrivals here go this
    # stop's way. If the feed predicts nothing here, all of them, not a guess.
    route_ids = (live.routes_by_stop.get(stop_id) or None) if line else None
    at = time.time()
    # A bus of an unknown branch comes once per branch of its number
    features = {}
    for name in lines:
        buses = vehicles_geojson(live, name, at, route_ids)["features"]
        for feature in on_path(conn, buses, stop_line_shapes(conn, stop_id, name)):
            features.setdefault(feature["id"], feature)
    return JSONResponse(
        content={"type": "FeatureCollection", "features": list(features.values())},
        media_type="application/geo+json",
    )


LineQ = Annotated[str, Query(pattern=LINE_NAME_PATTERN)]


@app.get("/api/v1/routes/search", response_model=list[Route])
def routes_by_query(q: LineQ, conn: Conn):
    return search_routes(conn, q)


@app.get("/api/v1/stops/{stop_id}/lines/{line}/geojson")
def stop_line_paths_api(stop_id: str, line: str, conn: Conn):
    """The path of a line that stops here, the way it comes to this stop."""
    lines = stop_lines(conn, stop_id)
    if lines is None:
        raise HTTPException(status_code=404, detail="Stop not found")
    if line not in lines:
        raise HTTPException(status_code=404, detail="Line doesn't stop here")
    return JSONResponse(
        content=stop_line_paths(conn, stop_id, line),
        media_type="application/geo+json",
    )


@app.get("/api/v1/routes/{route_id}/geojson")
def route_geojson_api(route_id: str, conn: Conn):
    if not route_exists(conn, route_id):
        raise HTTPException(status_code=404, detail="Route not found")
    return JSONResponse(
        content=route_geojson(conn, route_id), media_type="application/geo+json"
    )


@app.get("/api/v1/routes/{route_id}/vehicles")
def route_vehicles_api(route_id: str, conn: Conn, live: Live):
    route = get_route(conn, route_id)
    if route is None:
        raise HTTPException(status_code=404, detail="Route not found")
    return JSONResponse(
        content={
            "type": "FeatureCollection",
            # Only the ones on one of its paths (on_path)
            "features": on_path(
                conn,
                vehicles_geojson(live, route.route_short_name, time.time())["features"],
                [d.shape_id for d in route_directions(conn, route_id)],
            ),
        },
        media_type="application/geo+json",
    )


@app.get("/routes", response_class=HTMLResponse, include_in_schema=False)
def routes_page(request: Request, conn: Conn):
    return templates.TemplateResponse(
        request, "routes.html", {"groups": line_groups(conn)}
    )


@app.get(
    "/partials/routes/search", response_class=HTMLResponse, include_in_schema=False
)
def search_routes_partial(
    request: Request, conn: Conn, q: Annotated[str, Query(max_length=100)] = ""
):
    q = q.strip()
    if not LINE_NAME.fullmatch(q):
        return HTMLResponse("")
    routes = search_routes(conn, q)
    headsigns = route_headsigns(conn, [r.route_id for r in routes])
    return templates.TemplateResponse(
        request, "partials/routes.html", {"routes": routes, "headsigns": headsigns}
    )


def route_or_404(conn: Connection, route_id: str) -> Route:
    route = get_route(conn, route_id)
    if route is None:
        raise HTTPException(status_code=404, detail="Route not found")
    return route


def direction_panel(
    conn: Connection, live: LiveFeed, route: Route, direction: Direction, at: datetime
) -> dict:
    """What the line's panel says about one direction: its live buses, how
    often it leaves now, and its stops in order with the buses between them."""
    name = route.route_short_name
    # In the feed at all, even with no bus right now: "0 en vivo" is news,
    # a line the feed doesn't carry is "solo horario". Before the first
    # positions (just started, or the feed down since then) we can't tell
    number = line_number(name)
    if live.vehicles_at is None:
        reports_live = None
    else:
        reports_live = name in live.lines.values() or (
            number is not None and number in live.unknown_branch.values()
        )
    buses = [
        BusOnRoute(
            label=f["properties"]["label"],
            lon=f["geometry"]["coordinates"][0],
            lat=f["geometry"]["coordinates"][1],
            branch_known=f["properties"]["branch_known"],
        )
        for f in on_path(
            conn,
            vehicles_geojson(live, name, time.time())["features"],
            [direction.shape_id],
        )
        if f["properties"]["direction_id"] == direction.direction_id
    ]
    departures = recent_departures(conn, route.route_id, direction.direction_id, at)
    return {
        "route": route,
        "direction": direction,
        "reports_live": reports_live,
        "live_count": sum(b.branch_known for b in buses),
        "unsure_count": sum(not b.branch_known for b in buses),
        "headway": headway_minutes(departures),
        "departures": len(departures),
        "buses_after": place_buses(direction.stops, buses),
    }


@app.get("/routes/{route_id}", response_class=HTMLResponse, include_in_schema=False)
def route_page(route_id: str, request: Request, conn: Conn, live: Live, at: Now):
    route = route_or_404(conn, route_id)
    directions = route_directions(conn, route_id)
    context = {
        "route": route,
        "directions": directions,
        "ends": trip_ends([(d.direction_id, d.trip_headsign) for d in directions]),
    }
    # The first direction comes with the page; the buttons load the other
    if directions:
        context |= direction_panel(conn, live, route, directions[0], at)
    return templates.TemplateResponse(request, "route.html", context)


@app.get(
    "/partials/routes/{route_id}/directions/{direction_id}",
    response_class=HTMLResponse,
    include_in_schema=False,
)
def route_direction_partial(
    route_id: str,
    direction_id: int,
    request: Request,
    conn: Conn,
    live: Live,
    at: Now,
):
    route = route_or_404(conn, route_id)
    direction = next(
        (d for d in route_directions(conn, route_id) if d.direction_id == direction_id),
        None,
    )
    if direction is None:
        raise HTTPException(status_code=404, detail="Direction not found")
    return templates.TemplateResponse(
        request,
        "partials/route_direction.html",
        direction_panel(conn, live, route, direction, at),
    )


# The trip planner (planner.py, trips.py)


@dataclass
class Trips:
    origin: Place
    destination: Place
    options: list[TripOption]
    # The ends are within walking distance: how long it is on foot
    walk_min: int | None
    # Which end has no stop within its limit (MAX_WALK_M from the origin,
    # END_MAX_WALK_M to the destination): "origin", "destination" or None
    no_stops: str | None


def find_trips(
    conn: Connection, live: LiveFeed, origin: Place, destination: Place, at: datetime
) -> Trips:
    """The planner's options for leaving now, each with its first bus (the
    stop's own arrivals: "salí en" says what the stop's panel says), when
    you get there and its GeoJSON."""
    distance = distance_m(origin, destination)
    walk_min = walk_minutes(distance) if distance <= MAX_WALK_M else None
    origins = stops_near(conn, origin.lat, origin.lon)
    destinations = stops_near(conn, destination.lat, destination.lon, END_MAX_WALK_M)
    no_stops = None if origins else "origin"
    if no_stops is None and not destinations:
        no_stops = "destination"
    at = at.astimezone(BUENOS_AIRES)
    service = service_for(conn, at.date())
    if no_stops or service is None:
        return Trips(origin, destination, [], walk_min, no_stops)

    start_s = at.hour * 3600 + at.minute * 60 + at.second
    # Like the stop's arrivals: without a fresh feed, only the schedule
    index = None if feed_health(live).status == "degraded" else live.index
    planned = plan(conn, origins, destinations, service, start_s, index, at.timestamp())
    paths = iter(bus_paths(conn, [leg.ride for o in planned for leg in o.legs]))
    options = []
    for o in planned:
        ride = o.legs[0].ride
        bus, leave = first_bus(
            arrivals_for(conn, live, ride.board.stop_id, at, ride.line), ride
        )
        options.append(
            TripOption(
                **o.model_dump(),
                first_bus=bus,
                leave_in_min=leave,
                arrive_at=arrive_at(at, arrival_min(o, bus)),
                geojson=option_geojson(
                    origin, destination, o, [next(paths) for _ in o.legs]
                ),
            )
        )
    return Trips(origin, destination, options, walk_min, None)


@app.get("/api/v1/trips", response_model=list[TripOption])
def trips_api(
    conn: Conn,
    live: Live,
    at: Now,
    from_lat: Lat,
    from_lon: Lon,
    to_lat: OptLat = None,
    to_lon: OptLon = None,
    to_stop: Annotated[str | None, Query(max_length=50)] = None,
):
    """From a point to a point (to_lat, to_lon) or to a stop (to_stop), with
    one bus or two, leaving now: the best, the fastest and the one with
    least walking. Points, not addresses: geocode them first. The query
    string never reaches the logs (DropQueryString)."""
    if to_stop is not None:
        destination = stop_place(conn, to_stop)
        if destination is None:
            raise HTTPException(status_code=404, detail="Stop not found")
    elif to_lat is not None and to_lon is not None:
        destination = Place(lat=to_lat, lon=to_lon, label="")
    else:
        raise HTTPException(
            status_code=422, detail="Give to_lat and to_lon, or to_stop"
        )
    origin = Place(lat=from_lat, lon=from_lon, label="")
    return find_trips(conn, live, origin, destination, at).options


TripQ = Annotated[str, Query(max_length=200)]


@app.get("/trips", response_class=HTMLResponse, include_in_schema=False)
def trips_page(
    request: Request,
    to: TripQ = "",
    from_q: Annotated[str, Query(alias="from", max_length=200)] = "",
):
    """ "¿A dónde vas?": the form, the options in the sheet and the map.
    With ?to (and ?from), the form comes filled and trips.js searches."""
    return templates.TemplateResponse(
        request, "trips.html", {"to": to.strip(), "from_q": from_q.strip()}
    )


@app.get("/partials/trips", response_class=HTMLResponse, include_in_schema=False)
async def trips_partial(
    request: Request,
    engine: DbEngine,
    geocoder: GeocoderDep,
    live: Live,
    at: Now,
    to: TripQ = "",
    from_q: Annotated[str, Query(alias="from", max_length=200)] = "",
    lat: OptLat = None,
    lon: OptLon = None,
):
    """The options from the location (lat, lon) or an address (from) to an
    address (to). Like address_stops_partial, it takes the engine: no
    connection held while Nominatim answers."""
    to, from_q = to.strip(), from_q.strip()
    if len(to) < 3:
        return message("Escribí a dónde vas, por ejemplo Av. Corrientes 1200.")
    if from_q:
        if len(from_q) < 3:
            return message("Escribí desde dónde salís, por ejemplo Triunvirato 3424.")
        origin = await geocode(
            geocoder, from_q, "No encontramos la dirección de donde salís."
        )
        if isinstance(origin, HTMLResponse):
            return origin
    elif lat is not None and lon is not None:
        origin = Place(lat=lat, lon=lon, label="Tu ubicación")
    else:
        return message("No sabemos dónde estás: escribí desde dónde salís.")
    destination = await geocode(geocoder, to, "No encontramos a dónde vas.")
    if isinstance(destination, HTMLResponse):
        return destination

    def search():
        with engine.connect() as conn:
            return find_trips(conn, live, origin, destination, at)

    trips = await run_in_threadpool(search)
    return templates.TemplateResponse(
        request,
        "partials/trips.html",
        {"trips": trips, "max_walk_m": MAX_WALK_M, "end_max_walk_m": END_MAX_WALK_M},
    )
