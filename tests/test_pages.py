import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from notibondi.main import app, docs_urls, message

STATIC = Path(__file__).parent.parent / "src/notibondi/static"

# Most pages don't touch the database, so they don't need the client fixture.
# The lines page does (its select lists the lines): those tests use with_db.
client = TestClient(app)


@pytest.fixture
def with_db(client):
    return client


# The home page: your favorite stop


def test_index_returns_html_page():
    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<title>notibondi</title>" in response.text
    assert '<h1 class="brand">notibondi</h1>' in response.text


def test_index_links_css_and_htmx():
    html = client.get("/").text

    assert "/static/style.css" in html
    assert "/static/htmx.min.js" in html


def test_index_has_no_nearby_stops():
    # They're on /stops: the home page only shows your favorite
    html = client.get("/").text

    assert 'id="stops"' not in html
    assert "/static/location.js" not in html


def test_index_is_not_in_api_docs():
    paths = client.get("/openapi.json").json()["paths"]

    assert "/" not in paths
    assert "/stops" not in paths


# The static files


def test_static_serves_htmx():
    response = client.get("/static/htmx.min.js")

    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]
    assert response.text.startswith("var htmx=")


def test_static_serves_css():
    response = client.get("/static/style.css")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")


def test_static_serves_location_script():
    response = client.get("/static/location.js")

    assert response.status_code == 200
    assert "/partials/stops/nearby" in response.text


def test_static_serves_the_ui_script():
    response = client.get("/static/ui.js")

    assert response.status_code == 200
    assert "aria-expanded" in response.text


# The stops page: nearby stops, by location or address


def test_stops_page_has_its_own_title_and_heading():
    response = client.get("/stops")

    assert response.status_code == 200
    assert "<title>Paradas cercanas · notibondi</title>" in response.text
    assert '<h1 id="sheet-title">Paradas cercanas</h1>' in response.text
    # The name in the header goes back home
    assert '<a class="brand" href="/">notibondi</a>' in response.text


def test_stops_page_loads_location_script_and_stops_container():
    html = client.get("/stops").text

    assert "/static/location.js" in html
    assert 'id="stops"' in html


def test_stops_page_shows_a_loading_message_before_the_stops_arrive():
    # Without it, the page is blank while the browser asks for the location,
    # and "loading" looks the same as "broken"
    html = client.get("/stops").text

    assert "Buscando paradas cerca tuyo…" in html


def test_stops_page_has_an_address_form_that_searches_on_enter():
    html = client.get("/stops").text

    assert '<form id="address-form"' in html
    assert 'hx-get="/partials/stops/address"' in html
    assert 'hx-target="#stops"' in html
    assert 'id="address" name="q"' in html
    # Nominatim's policy forbids searching while typing: only the form's
    # submit (Enter or the button) may trigger it
    form = html[html.index('<form id="address-form"') : html.index("</form>")]
    assert "hx-trigger" not in form


def test_stops_page_has_search_input_wired_to_the_partial():
    html = client.get("/stops").text

    assert 'id="search"' in html
    assert 'name="q"' in html
    assert 'hx-get="/partials/stops/search"' in html
    assert 'hx-target="#search-results"' in html
    assert 'id="search-results"' in html


# The sections, on every page: a bar at the bottom on a phone

PAGES = ["/", "/favorites", "/trips", "/stops", "/routes"]


def tabs_of(html: str) -> str:
    return html[html.index('<nav class="tabs"') : html.index("</nav>")]


def test_every_page_has_the_three_sections(with_db):
    for url in PAGES:
        html = with_db.get(url).text
        tabs = (
            tabs_of(html)
            .replace(' aria-current="page"', "")
            .replace(' aria-current="true"', "")
        )

        assert '<nav class="tabs" aria-label="Secciones">' in html
        assert 'href="/"><svg' in tabs and "</svg>Inicio</a>" in tabs
        assert 'href="/stops"><svg' in tabs and "</svg>Paradas cercanas</a>" in tabs
        assert 'href="/routes"><svg' in tabs and "</svg>Líneas</a>" in tabs
        # Favorites is reached from the home page, not from the bar
        assert "/favorites" not in tabs
        assert "/static/ui.js" in html


def test_the_old_menu_is_gone(with_db):
    html = with_db.get("/").text

    assert '<details class="menu">' not in html
    assert "menu" not in (STATIC / "ui.js").read_text()


def test_the_bar_marks_the_page_you_are_on(with_db):
    for url in ["/", "/stops", "/routes"]:
        tabs = tabs_of(with_db.get(url).text)

        assert tabs.count("aria-current") == 1
        assert f'<a href="{url}" aria-current="page">' in tabs


def test_the_bar_marks_the_section_of_pages_without_a_tab(with_db):
    # The favorites are part of the home page
    tabs = tabs_of(with_db.get("/favorites").text)

    assert tabs.count("aria-current") == 1
    assert '<a href="/" aria-current="true">' in tabs


def test_the_home_page_links_to_the_favorites(with_db):
    assert 'href="/favorites"' in with_db.get("/").text


def test_the_lines_page_is_called_mapa_de_líneas(with_db):
    html = with_db.get("/routes").text

    assert "<title>Mapa de líneas · notibondi</title>" in html
    assert '<h1 id="sheet-title">Mapa de líneas</h1>' in html
    assert "Buscar línea" not in html


def test_the_lines_page_has_a_map(with_db):
    html = with_db.get("/routes").text

    assert '<div id="lines-map"></div>' in html
    assert "/static/maplibre-gl.js" in html
    assert "/static/lines_map.js" in html


def test_the_lines_map_fills_the_screen_with_the_picker_in_a_sheet(with_db):
    # Like the stops page: the map behind, the line picker over it
    html = with_db.get("/routes").text

    assert "map-page full-map" in html
    assert (
        '<section id="sheet" class="sheet" data-height="half" data-map="lines-map"'
        in html
    )
    assert "/static/sheet.js" in html
    assert html.index('id="sheet"') < html.index('id="line-select"')


def test_the_lines_map_starts_at_the_obelisco():
    # Without a location, the map still shows the city, not the middle of the sea
    js = client.get("/static/lines_map.js").text

    assert "-58.3816, -34.6037" in js


# Hardening: no eval for htmx, escaped messages, docs that can be turned off


TEMPLATES = Path(__file__).parent.parent / "src" / "notibondi" / "templates"


def test_no_hx_trigger_has_an_expression():
    # change[...] runs through new Function, which a CSP without 'unsafe-eval'
    # blocks. allowEval is off, so it wouldn't work anyway
    triggers = [
        trigger
        for path in TEMPLATES.rglob("*.html")
        for trigger in re.findall(r'hx-trigger="([^"]*)"', path.read_text())
    ]
    assert triggers
    assert not [trigger for trigger in triggers if "[" in trigger]


def test_every_page_turns_off_htmx_eval():
    html = client.get("/").text
    assert '<meta name="htmx-config" content=\'{"allowEval": false}\'>' in html


def test_message_escapes_its_text():
    body = message("<script>alert(1)</script>").body.decode()
    assert "<script>" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body


def test_docs_are_there_by_default():
    assert client.get("/openapi.json").status_code == 200


def test_docs_can_be_turned_off():
    bare = TestClient(FastAPI(**docs_urls(False)))
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert bare.get(path).status_code == 404


def test_every_page_has_one_main_landmark(with_db):
    # Screen readers jump to it; Lighthouse asks for it
    for url in PAGES:
        html = with_db.get(url).text

        assert html.count("<main>") == 1, url
        assert html.index("</header>") < html.index("<main>"), url
