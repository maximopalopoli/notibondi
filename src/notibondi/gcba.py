import json
import os
import socket

import httpx2
from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2

from notibondi.config import Settings
from notibondi.limited import ResponseTooLarge, read_limited


class GcbaError(Exception):
    """Any failure getting the feed: network, bad status or bad body."""


# A healthy server connects in well under a second. When the GCBA was down
# on 2026-11-16, each try waited 30 s to fail with ConnectTimeout; with a
# short connect timeout it fails in 5 s and the backoff retries sooner.
CONNECT_TIMEOUT = 5
# On 2026-11-17 the feed was 8.9 MB and the server took 23 to 37 s to send
# the first byte, so 35 s cut off good downloads
TRIP_UPDATES_TIMEOUT = httpx2.Timeout(45, connect=CONNECT_TIMEOUT)
# The full feed is ~1.5 MB. Five good downloads on 2026-11-16 took 1.5 to
# 19 s, so 20 s would cut off good ones.
VEHICLE_POSITIONS_TIMEOUT = httpx2.Timeout(30, connect=CONNECT_TIMEOUT)
# The JSON is ~3 MB, but on 2026-11-17 the server took 23 s to send it
ROUTE_NAMES_TIMEOUT = httpx2.Timeout(60, connect=CONNECT_TIMEOUT)

# The most each feed may weigh, about 5 times its usual size: past that it's
# something broken, and keeping the last good data beats an OOM kill
MB = 1_000_000
TRIP_UPDATES_MAX_BYTES = 50 * MB
VEHICLE_POSITIONS_MAX_BYTES = 10 * MB
ROUTE_NAMES_MAX_BYTES = 20 * MB


def _os_reason(exc: BaseException) -> str:
    """Why the connection failed, from the OS error under the httpx one:
    "Name or service not known" (DNS), "Connection refused"... Never str() of
    the httpx error itself, which could carry the URL, and so the secret."""
    e: BaseException | None = exc
    while e is not None:
        if isinstance(e, socket.gaierror):
            return e.strerror or ""
        if isinstance(e, OSError) and e.errno and e.errno > 0:
            return os.strerror(e.errno)
        e = e.__cause__ or e.__context__
    return ""


async def _get(
    client: httpx2.AsyncClient,
    settings: Settings,
    path: str,
    timeout: httpx2.Timeout,
    max_bytes: int,
    params: dict[str, str] | None = None,
) -> bytes:
    all_params = {
        "client_id": settings.gcba_client_id,
        "client_secret": settings.gcba_client_secret.get_secret_value(),
        **(params or {}),
    }

    url = f"{settings.gcba_base_url}{path}"
    try:
        # Streamed, to stop reading at max_bytes; leaving the block closes it
        async with client.stream(
            "GET", url, params=all_params, timeout=timeout
        ) as resp:
            if resp.status_code != 200:
                raise GcbaError(f"unexpected status {resp.status_code}")
            return await read_limited(resp, max_bytes)
    except httpx2.RequestError as e:
        reason = _os_reason(e)
        detail = f" ({reason})" if reason else ""
        raise GcbaError(f"request failed: {type(e).__name__}{detail}") from e
    except ResponseTooLarge as e:
        raise GcbaError(str(e)) from e


async def _fetch_feed(
    client: httpx2.AsyncClient,
    settings: Settings,
    path: str,
    timeout: httpx2.Timeout,
    max_bytes: int,
) -> gtfs_realtime_pb2.FeedMessage:
    body = await _get(client, settings, path, timeout, max_bytes)
    feed = gtfs_realtime_pb2.FeedMessage()
    try:
        feed.ParseFromString(body)
    except DecodeError as e:
        raise GcbaError("response is not a valid protobuf") from e
    return feed


async def fetch_trip_updates(
    client: httpx2.AsyncClient, settings: Settings
) -> gtfs_realtime_pb2.FeedMessage:
    return await _fetch_feed(
        client,
        settings,
        "/colectivos/tripUpdates",
        TRIP_UPDATES_TIMEOUT,
        TRIP_UPDATES_MAX_BYTES,
    )


async def fetch_vehicle_positions(
    client: httpx2.AsyncClient, settings: Settings
) -> gtfs_realtime_pb2.FeedMessage:
    return await _fetch_feed(
        client,
        settings,
        "/colectivos/vehiclePositions",
        VEHICLE_POSITIONS_TIMEOUT,
        VEHICLE_POSITIONS_MAX_BYTES,
    )


async def fetch_route_names(
    client: httpx2.AsyncClient, settings: Settings
) -> dict[str, str]:
    """The line name of each live route_id with a bus right now: {"834": "152"}.

    From vehiclePositionsSimple, a JSON list of buses. Its positions are not
    used: it has fewer buses than vehiclePositions (8,439 vs 10,274 on
    2026-11-17), but it's the only feed that has the line names.
    """
    body = await _get(
        client,
        settings,
        "/colectivos/vehiclePositionsSimple",
        ROUTE_NAMES_TIMEOUT,
        ROUTE_NAMES_MAX_BYTES,
    )
    try:
        return {
            str(bus["route_id"]): bus["route_short_name"]
            for bus in json.loads(body)
            if bus.get("route_id") and bus.get("route_short_name")
        }
    except (ValueError, TypeError, AttributeError) as e:
        raise GcbaError("response is not a JSON list of buses") from e
