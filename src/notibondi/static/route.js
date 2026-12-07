// The line page: the map is the screen (route_layers.js draws the branch),
// and the sheet (sheet.js) has the direction picker and the stops of the
// picked direction (htmx). The map shows only that direction.
const el = document.getElementById("map");
const picker = document.querySelector(".directions");

const map = new maplibregl.Map({
  container: el,
  center: [-58.44, -34.61], // [lon, lat], only until the route is drawn
  zoom: 11,
  // A light grey vector style, so the route is the main thing on the map.
  // It brings its own attribution (basemap.js).
  style: Basemap.style(),
});

// The direction the panel shows (its first one comes with the page)
function current() {
  return Number(document.getElementById("direction")?.dataset.direction ?? 0);
}

map.on("load", () => {
  // No legend under the map: the picker is in the sheet. The route fits
  // in the part of the map the sheet doesn't cover
  RouteLayers.add(map, {
    legend: false,
    padding: () => ({ top: 40, left: 40, right: 40, bottom: Sheet.covered() + 40 }),
  });
  if (picker) RouteLayers.showDirection(map, current());
  RouteLayers.show(map, { geojson: el.dataset.geojsonUrl, vehicles: el.dataset.vehiclesUrl });
});

// A direction picked: pressed at once, and only it on the map; htmx
// brings its stops
picker?.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-direction]");
  if (!button) return;
  for (const b of picker.querySelectorAll("button")) {
    b.setAttribute("aria-pressed", String(b === button));
  }
  if (map.loaded()) RouteLayers.showDirection(map, Number(button.dataset.direction));
});
