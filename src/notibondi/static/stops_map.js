// The map on the stops page, the whole screen behind the list's sheet
// (sheet.js): where you are (or the address you searched), the stops near
// you, and the buses of the line you tapped under a stop. Tapping a stop
// on the map opens its panel (ui.js), and Back goes back to the list. With
// the panel open, its live lines go on the map: their buses and paths.

const mapEl = document.getElementById("stops-map");
const stopsEl = document.getElementById("stops");

const ME = "#1a56c4";
const BUS = "#facc15";
// Each path comes in its line's color (properties.color, the same as its
// chip); this dark one only if a path came without it
const PATH = "#374151";
const VEHICLES_EVERY_MS = 30_000;

const EMPTY = { type: "FeatureCollection", features: [] };

let map = null;
let ready = false;
// What to draw once the map has loaded (the first stops usually come before)
let pending = null;
let selectedStop = null;
// The lines whose buses and paths are on the map: the one tapped under the
// open stop, or the live ones of its panel
let selectedLines = [];
let vehiclesTimer = null;

function point(lon, lat, properties = {}) {
  return { type: "Feature", geometry: { type: "Point", coordinates: [lon, lat] }, properties };
}

// The stops list as GeoJSON, read from the data-* attributes of the partial
function readList() {
  const list = stopsEl.querySelector("ul.stops[data-origin-lat]");
  if (!list) return null;
  const origin = point(Number(list.dataset.originLon), Number(list.dataset.originLat));
  const stops = [...list.querySelectorAll(":scope > li[data-lat]")].map((li) =>
    point(Number(li.dataset.lon), Number(li.dataset.lat), {
      stop_id: li.dataset.stopId,
      name: li.querySelector("strong").textContent,
    }),
  );
  return { origin, stops };
}

// What the map fits must stay inside what you see: under the address box,
// above the sheet
function padding(around) {
  return { top: 80, left: around, right: around, bottom: Sheet.covered() + around };
}

function createMap() {
  try {
    map = new maplibregl.Map({
      container: mapEl,
      center: [-58.44, -34.61],
      zoom: 15,
      style: Basemap.style(),
    });
  } catch (error) {
    // No WebGL, for example: the list works the same without the map, and
    // takes the whole screen
    console.error("could not create the map", error);
    mapEl.hidden = true;
    map = null;
    Sheet.show("full");
    return;
  }

  map.on("load", () => {
    map.addSource("stops", { type: "geojson", data: EMPTY });
    map.addSource("origin", { type: "geojson", data: EMPTY });
    map.addSource("vehicles", { type: "geojson", data: EMPTY });
    map.addSource("path", { type: "geojson", data: EMPTY });

    // The lines' paths, under everything, with arrows the way they go: one
    // arrow image per color (pathData adds them)
    map.addLayer({
      id: "path",
      type: "line",
      source: "path",
      layout: { "line-join": "round", "line-cap": "round" },
      paint: { "line-color": ["coalesce", ["get", "color"], PATH], "line-width": 4, "line-opacity": 0.8 },
    });
    map.addLayer({
      id: "path-arrows",
      type: "symbol",
      source: "path",
      layout: {
        "symbol-placement": "line",
        "symbol-spacing": 80,
        "icon-image": ["get", "arrow"],
        "icon-allow-overlap": true,
        "icon-ignore-placement": true,
      },
    });

    map.addLayer({
      id: "stops",
      type: "circle",
      source: "stops",
      paint: {
        "circle-radius": 6,
        "circle-color": "#ffffff",
        "circle-stroke-color": "#374151",
        "circle-stroke-width": 2,
      },
    });
    // The open stop, bigger and blue, drawn over the others
    map.addLayer({
      id: "stop-selected",
      type: "circle",
      source: "stops",
      filter: ["==", ["get", "stop_id"], ""],
      paint: {
        "circle-radius": 9,
        "circle-color": "#ffffff",
        "circle-stroke-color": ME,
        "circle-stroke-width": 4,
      },
    });
    // Each bus in its line's color, like its path, with a ring that stands
    // out from it (properties.outline: white on a dark color, black on a
    // light one). Faded when its branch is unknown, like on the line map
    map.addLayer({
      id: "vehicles",
      type: "circle",
      source: "vehicles",
      paint: {
        "circle-radius": 8,
        "circle-color": ["coalesce", ["get", "color"], BUS],
        "circle-opacity": ["case", ["get", "branch_known"], 1, 0.45],
        "circle-stroke-color": ["coalesce", ["get", "outline"], "#000000"],
        "circle-stroke-width": ["case", ["get", "branch_known"], 3, 1.5],
      },
    });
    // You on top of everything: a blue dot with a white border
    map.addLayer({
      id: "origin",
      type: "circle",
      source: "origin",
      paint: {
        "circle-radius": 8,
        "circle-color": ME,
        "circle-stroke-color": "#ffffff",
        "circle-stroke-width": 3,
      },
    });

    // Tapping a stop on the map opens its panel, over the list, with its
    // own address (/stops/{id}): its "Ver parada" link does that (ui.js)
    map.on("click", "stops", (event) => {
      const id = event.features[0].properties.stop_id;
      const link = stopsEl.querySelector(`li[data-stop-id="${CSS.escape(id)}"] > a.open-detail`);
      if (!link) return;
      select(id);
      link.click();
    });
    // Tapping a bus says which line it is (the map has no labels)
    map.on("click", "vehicles", (event) => {
      const bus = event.features[0];
      const { line, branch_known } = bus.properties;
      new maplibregl.Popup({ closeButton: false })
        .setLngLat(bus.geometry.coordinates)
        .setText(branch_known ? `Línea ${line}` : `Línea ${line} (ramal desconocido)`)
        .addTo(map);
    });
    for (const layer of ["stops", "vehicles"]) {
      map.on("mouseenter", layer, () => (map.getCanvas().style.cursor = "pointer"));
      map.on("mouseleave", layer, () => (map.getCanvas().style.cursor = ""));
    }

    ready = true;
    if (pending) draw(pending);
  });
}

function draw({ origin, stops }) {
  if (!ready) {
    pending = { origin, stops };
    return;
  }
  pending = null;
  map.getSource("origin").setData({ type: "FeatureCollection", features: [origin] });
  map.getSource("stops").setData({ type: "FeatureCollection", features: stops });
  select(null);

  const bounds = new maplibregl.LngLatBounds();
  bounds.extend(origin.geometry.coordinates);
  for (const stop of stops) bounds.extend(stop.geometry.coordinates);
  // maxZoom: with a single stop next to you, don't zoom into one building
  map.fitBounds(bounds, { padding: padding(40), maxZoom: 17, animate: false });
}

// The stop whose arrivals are open: highlight it. No buses until a line is tapped.
function select(stopId) {
  selectedStop = stopId;
  showLines([]);
  for (const li of stopsEl.querySelectorAll("ul.stops > li.selected")) {
    li.classList.remove("selected");
  }
  if (stopId) {
    stopsEl.querySelector(`li[data-stop-id="${CSS.escape(stopId)}"]`)?.classList.add("selected");
  }
  if (!ready) return;
  map.setFilter("stop-selected", ["==", ["get", "stop_id"], stopId ?? ""]);
}

// The buses and paths of these lines of the open stop, or none ([])
function showLines(lines) {
  selectedLines = lines;
  clearTimeout(vehiclesTimer);
  for (const button of stopsEl.querySelectorAll(".line[data-line]")) {
    const li = button.closest("li[data-stop-id]");
    const on = li?.dataset.stopId === selectedStop && lines.includes(button.dataset.line);
    button.setAttribute("aria-pressed", String(on));
  }
  for (const note of stopsEl.querySelectorAll(".no-live-line")) note.remove();
  if (ready) {
    map.getSource("vehicles").setData(EMPTY);
    map.getSource("path").setData(EMPTY);
  }
  if (lines.length > 0 && ready) {
    loadPaths();
    refreshVehicles(true);
  }
}

// Is it still the same stop and lines as when a request went out?
function stillShowing(stopId, lines) {
  return stopId === selectedStop && lines === selectedLines;
}

// One GeoJSON from one request per line
async function fetchLines(stopId, lines, url) {
  const stop = encodeURIComponent(stopId);
  const collections = await Promise.all(
    lines.map(async (line) => {
      const response = await fetch(url(stop, encodeURIComponent(line)));
      if (!response.ok) throw new Error(`status ${response.status}`);
      return response.json();
    }),
  );
  return { type: "FeatureCollection", features: collections.flatMap((c) => c.features) };
}

// Each path with the arrow of its color
function pathData(data) {
  for (const feature of data.features) {
    const color = feature.properties.color ?? PATH;
    const arrow = `arrow-${color}`;
    if (!map.hasImage(arrow)) map.addImage(arrow, RouteLayers.arrowImage(color), { pixelRatio: 2 });
    feature.properties.arrow = arrow;
  }
  return data;
}

// The paths don't move: once, not every 30 s
async function loadPaths() {
  const stopId = selectedStop;
  const lines = selectedLines;
  try {
    const data = await fetchLines(stopId, lines, (stop, line) => `/api/v1/stops/${stop}/lines/${line}/geojson`);
    if (stillShowing(stopId, lines)) map.getSource("path").setData(pathData(data));
  } catch (error) {
    // The buses still show without them
    console.error("could not load the paths", error);
  }
}

// "No live buses" under the lines, so an empty map doesn't look broken
function noLiveNote(line) {
  const lines = stopsEl.querySelector(`li[data-stop-id="${CSS.escape(selectedStop)}"] > .lines`);
  if (!lines) return;
  const note = document.createElement("p");
  note.className = "note no-live-line";
  note.textContent = `La ${line} no tiene colectivos en vivo ahora.`;
  lines.after(note);
}

// The stop and its nearest buses, so you see them coming without zooming out
function fitNearest(features) {
  const stop = map
    .getSource("stops")
    .serialize()
    .data.features.find((f) => f.properties.stop_id === selectedStop);
  if (!stop) return;
  const [lon, lat] = stop.geometry.coordinates;
  const far = (f) => (f.geometry.coordinates[0] - lon) ** 2 + (f.geometry.coordinates[1] - lat) ** 2;
  const bounds = new maplibregl.LngLatBounds();
  bounds.extend([lon, lat]);
  for (const f of [...features].sort((a, b) => far(a) - far(b)).slice(0, 3)) {
    bounds.extend(f.geometry.coordinates);
  }
  map.fitBounds(bounds, { padding: padding(50), maxZoom: 16 });
}

async function refreshVehicles(first = false) {
  const stopId = selectedStop;
  const lines = selectedLines;
  // A hidden tab doesn't need new positions; check again in the next round
  if (!document.hidden) {
    try {
      // ?line=: only the buses going this stop's way
      const data = await fetchLines(stopId, lines, (stop, line) => `/api/v1/stops/${stop}/vehicles?line=${line}`);
      // Another stop or line may have been tapped while these were loading
      if (!stillShowing(stopId, lines)) return;
      map.getSource("vehicles").setData(data);
      stopsEl.querySelector(".no-live-line")?.remove();
      if (data.features.length === 0) {
        if (lines.length === 1) noLiveNote(lines[0]);
      } else if (first) fitNearest(data.features);
    } catch (error) {
      console.error("could not load the buses", error);
    }
  }
  if (stillShowing(stopId, lines)) {
    vehiclesTimer = setTimeout(refreshVehicles, VEHICLES_EVERY_MS);
  }
}

// A new list of stops (location or address): draw it
document.body.addEventListener("htmx:afterSwap", (event) => {
  if (event.detail.target !== stopsEl) return;
  // A new list (or an error) is something to read: up from peek
  if (Sheet.height() === "peek") Sheet.show("half");
  const found = readList();
  if (!found || found.stops.length === 0) {
    // An error or no stops nearby: nothing left on the map
    select(null);
    if (ready) {
      map.getSource("stops").setData(EMPTY);
      map.getSource("origin").setData(EMPTY);
    }
    pending = null;
    return;
  }
  if (map) draw(found);
});

// The map is there from the start, behind the sheet: the city until the
// stops come
createMap();

// "Ver parada" in the list: the stop goes blue on the map too
stopsEl.addEventListener("click", (event) => {
  const li = event.target.closest("a.open-detail")?.closest("li[data-stop-id]");
  if (li) select(li.dataset.stopId);
});

// Opening or closing a stop, from the list or the map (which clicks the
// button). ui.js sends the event.
stopsEl.addEventListener("stop-toggle", (event) => {
  const stopId = event.target.dataset.stopId;
  if (event.detail.open) select(stopId);
  // Closing another stop than the highlighted one changes nothing on the map
  else if (stopId === selectedStop) select(null);
});

// Tapping a line under a stop: its buses on the map; tapping it again hides them.
// The stop opens too, if it was closed, to see when they arrive.
stopsEl.addEventListener("click", (event) => {
  const button = event.target.closest(".line[data-line]");
  if (!button || !map) return;
  const li = button.closest("li[data-stop-id]");
  const stopButton = li.querySelector(":scope > .stop");
  // ui.js opens it right away and sends stop-toggle, which calls select()
  if (stopButton.getAttribute("aria-expanded") !== "true") stopButton.click();
  // Already open, but another stop was opened after it: this one again
  if (selectedStop !== li.dataset.stopId) select(li.dataset.stopId);
  const line = button.dataset.line;
  showLines(button.getAttribute("aria-pressed") === "true" ? [] : [line]);
  // To see them coming: the sheet down to half, if it covered the map
  if (selectedLines.length > 0 && Sheet.height() === "full") Sheet.show("half");
});

// A stop's panel (ui.js puts it in #detail, sheet.js inside the sheet): the
// lines it says come live go on the map, their buses and their paths. Not
// the scheduled ones, which have no bus to show, nor a bus of unknown branch,
// whose path we can't tell.
const detailEl = document.getElementById("detail");

function panelLiveLines() {
  const strongs = detailEl.querySelectorAll(".arrival:has(.tag-realtime):not(:has(.unsure)) .chip > strong");
  return [...new Set([...strongs].map((strong) => strong.textContent.trim()))];
}

// Its arrivals came, or came again (every 30 s)
detailEl.addEventListener("htmx:afterSwap", () => {
  const stopId = detailEl.querySelector(".detail-head")?.dataset.stopId;
  // The panel itself, before its arrivals: nothing yet
  if (!stopId || !detailEl.querySelector(".arrivals") || !map) return;
  const lines = panelLiveLines();
  if (stopId === selectedStop && lines.join() === selectedLines.join()) return;
  if (stopId !== selectedStop) select(stopId);
  showLines(lines);
});

// Back to the list: its map, without the panel's lines
new MutationObserver(() => {
  if (detailEl.hidden) showLines([]);
}).observe(detailEl, { attributes: true, attributeFilter: ["hidden"] });
