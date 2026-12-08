// The trip page: "Desde" empty means your location, which goes in the
// form's hidden lat and lon. Each option's card draws its trip on the map
// (data-geojson, from the server): walks dotted, buses in the line's color.
// The first option is drawn as soon as the options come.

const MESSAGES = {
  1: "No diste permiso para usar tu ubicación.",
  2: "No pudimos saber dónde estás.",
  3: "Tardó demasiado en obtener tu ubicación.",
};
const ME = "#1a56c4";
const END = "#14213d";
const WALK = "#475569";
// As in location.js
const SLOW_LOCATION_MS = 8000;
const EMPTY = { type: "FeatureCollection", features: [] };

const mapEl = document.getElementById("trips-map");
const form = document.getElementById("trip-form");
const fromInput = document.getElementById("trip-from");
const toInput = document.getElementById("trip-to");
const latInput = document.getElementById("trip-lat");
const lonInput = document.getElementById("trip-lon");
const trips = document.getElementById("trips");

let map = null;
let ready = false;
let pending = null;

function padding(around) {
  return { top: 150, left: around, right: around, bottom: Sheet.covered() + around };
}

function createMap() {
  try {
    map = new maplibregl.Map({
      container: mapEl,
      center: [-58.44, -34.61],
      zoom: 12,
      style: Basemap.style(),
    });
  } catch (error) {
    // No WebGL: the options work the same without the map
    console.error("could not create the map", error);
    mapEl.hidden = true;
    map = null;
    Sheet.show("full");
    return;
  }
  map.on("load", () => {
    map.addSource("trip", { type: "geojson", data: EMPTY });
    map.addLayer({
      id: "trip-walk",
      type: "line",
      source: "trip",
      filter: ["==", ["get", "kind"], "walk"],
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": WALK, "line-width": 3, "line-dasharray": [0.1, 2] },
    });
    map.addLayer({
      id: "trip-bus",
      type: "line",
      source: "trip",
      filter: ["==", ["get", "kind"], "bus"],
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": ["get", "color"], "line-width": 6 },
    });
    map.addLayer({
      id: "trip-bus-arrows",
      type: "symbol",
      source: "trip",
      filter: ["==", ["get", "kind"], "bus"],
      layout: {
        "symbol-placement": "line",
        "symbol-spacing": 80,
        "icon-image": ["get", "arrow"],
        "icon-allow-overlap": true,
        "icon-ignore-placement": true,
      },
    });
    // Where you get on and off: white with the dark ring, like a stop
    map.addLayer({
      id: "trip-stops",
      type: "circle",
      source: "trip",
      filter: ["in", ["get", "kind"], ["literal", ["board", "alight"]]],
      paint: {
        "circle-radius": 6,
        "circle-color": "#ffffff",
        "circle-stroke-color": "#374151",
        "circle-stroke-width": 2,
      },
    });
    // You (blue) and where you're going (dark), on top
    map.addLayer({
      id: "trip-ends",
      type: "circle",
      source: "trip",
      filter: ["in", ["get", "kind"], ["literal", ["origin", "destination"]]],
      paint: {
        "circle-radius": 8,
        "circle-color": ["case", ["==", ["get", "kind"], "origin"], ME, END],
        "circle-stroke-color": "#ffffff",
        "circle-stroke-width": 3,
      },
    });
    // Tapping a stop says which one it is and what to do there
    map.on("click", "trip-stops", (event) => {
      const stop = event.features[0];
      const { kind, name, line } = stop.properties;
      new maplibregl.Popup({ closeButton: false })
        .setLngLat(stop.geometry.coordinates)
        .setText(kind === "board" ? `Subí al ${line} en ${name}` : `Bajate en ${name}`)
        .addTo(map);
    });
    map.on("mouseenter", "trip-stops", () => (map.getCanvas().style.cursor = "pointer"));
    map.on("mouseleave", "trip-stops", () => (map.getCanvas().style.cursor = ""));
    ready = true;
    if (pending) draw(pending);
  });
}

// One arrow image per line color, made once
function withArrows(data) {
  for (const f of data.features) {
    if (f.properties.kind !== "bus") continue;
    const name = `arrow-${f.properties.color}`;
    if (!map.hasImage(name)) {
      map.addImage(name, RouteLayers.arrowImage(f.properties.color), { pixelRatio: 2 });
    }
    f.properties.arrow = name;
  }
  return data;
}

function draw(data) {
  if (!map) return;
  if (!ready) {
    pending = data;
    return;
  }
  pending = null;
  map.getSource("trip").setData(withArrows(data));
  const bounds = new maplibregl.LngLatBounds();
  for (const f of data.features) {
    const g = f.geometry;
    if (g.type === "Point") bounds.extend(g.coordinates);
    else for (const c of g.coordinates) bounds.extend(c);
  }
  if (!bounds.isEmpty()) map.fitBounds(bounds, { padding: padding(40), maxZoom: 16 });
}

function show(li) {
  for (const b of trips.querySelectorAll(".trip-show[aria-pressed]")) {
    b.setAttribute("aria-pressed", String(b.closest("li") === li));
  }
  draw(JSON.parse(li.dataset.geojson));
}

trips.addEventListener("click", (event) => {
  const button = event.target.closest(".trip-show");
  if (!button) return;
  const li = button.closest("li.trip");
  show(li);
  // On the phone, lower the sheet to see the trip
  if (Sheet.height() === "full") Sheet.show("half");
});

document.body.addEventListener("htmx:afterSwap", (event) => {
  if (event.detail.target !== trips) return;
  const first = trips.querySelector("li.trip");
  if (first) show(first);
  else if (map && ready) map.getSource("trip").setData(EMPTY);
  if (Sheet.height() === "peek") Sheet.show("half");
});

function showError(message) {
  const p = document.createElement("p");
  p.className = "error";
  p.setAttribute("role", "alert");
  p.textContent = message;
  trips.replaceChildren(p);
}

document.body.addEventListener("htmx:responseError", () => {
  showError("Hubo un problema en el servidor. Probá de nuevo en un rato.");
});
document.body.addEventListener("htmx:sendError", () => {
  showError("No hay conexión. Revisá tu internet y probá de nuevo.");
});

// Your location, asked once: the hidden inputs go with the form only when
// they have a value. With "Desde" written, the server uses that instead
let located = false;
function locate() {
  if (!navigator.geolocation) return;
  navigator.geolocation.getCurrentPosition(
    (position) => {
      latInput.value = position.coords.latitude.toFixed(6);
      lonInput.value = position.coords.longitude.toFixed(6);
      latInput.disabled = false;
      lonInput.disabled = false;
      located = true;
      if (waiting) {
        waiting = false;
        htmx.trigger(form, "submit");
      }
    },
    (error) => {
      if (waiting) {
        waiting = false;
        showError(`${MESSAGES[error.code] ?? MESSAGES[2]} Escribí desde dónde salís.`);
        fromInput.focus();
      }
    },
    { enableHighAccuracy: true, timeout: 10_000, maximumAge: 60_000 },
  );
}

// Sent with "Desde" empty before the location came: wait for it
let waiting = false;
form.addEventListener("htmx:confirm", (event) => {
  if (fromInput.value.trim() || located) return;
  event.preventDefault();
  waiting = true;
  const p = document.createElement("p");
  p.className = "note";
  p.textContent = "Buscando tu ubicación…";
  trips.replaceChildren(p);
  // The browser's own timeout starts only after the permission prompt is
  // answered: an ignored prompt would wait forever (see location.js)
  setTimeout(() => {
    if (!waiting) return;
    waiting = false;
    showError(`${MESSAGES[3]} Escribí desde dónde salís.`);
    fromInput.focus();
  }, SLOW_LOCATION_MS);
});

createMap();
locate();
// From the home page with a destination already written
if (toInput.value.trim()) htmx.trigger(form, "submit");
