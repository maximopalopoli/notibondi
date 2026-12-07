// The home page and /favorites, from the favorites this browser keeps
// (favorites.js).
// Home: a greeting by the browser's hour; "Tus lugares", the favorite
// stops as cards with the name you give them and their next bus; "Cerca
// tuyo", the nearest stop with its arrivals open; and your nearest
// favorite line. /favorites (the sections have data-all): every favorite
// stop and line in your order, to move them around.

const greeting = document.getElementById("greeting");
if (greeting) {
  const hour = new Date().getHours();
  greeting.textContent =
    hour >= 5 && hour < 12 ? "¡Buen día!" : hour >= 12 && hour < 20 ? "¡Buenas tardes!" : "¡Buenas noches!";
}

const ADD_HINT =
  '<li class="shortcut add"><a href="/stops">+ Agregar</a></li>';

// Each section: where it goes, what it asks the server, and what it says
// when there's nothing to ask. position: it waits for the location
const SECTIONS = [
  {
    id: "shortcuts",
    url: "/partials/home/shortcuts",
    param: "ids",
    saved: Favorites.list(),
    position: false,
    none:
      `<ul class="shortcuts">${ADD_HINT}</ul>` +
      '<p class="note">Marcá una parada con ☆ y aparece acá, con su próximo colectivo. ' +
      "Después le podés poner un nombre, como “Casa”.</p>",
  },
  {
    id: "closest",
    url: "/partials/stops/closest",
    position: true,
    none:
      '<p class="note">Activá la ubicación para ver lo que tenés cerca, ' +
      'o buscá una dirección en <a href="/stops">el mapa</a>.</p>',
  },
  {
    id: "favorite",
    url: "/partials/stops/favorite",
    param: "ids",
    saved: Favorites.list(),
    position: true,
    none:
      "<p>Todavía no tenés paradas favoritas. Marcalas con ☆ en " +
      '<a href="/stops">el mapa</a>.</p>',
  },
  {
    id: "favorite-line",
    url: "/partials/lines/favorite",
    param: "lines",
    saved: Favorites.lines(),
    position: true,
    none:
      "<p>Todavía no tenés líneas favoritas. Marcalas con ☆ en " +
      '<a href="/routes">Líneas</a>, al elegir el ramal.</p>',
  },
]
  .map((section) => ({ ...section, target: document.getElementById(section.id) }))
  .filter((section) => section.target);

// Asks only for what is saved; "Cerca tuyo" has nothing saved, only a place
const empty = (section) => section.saved !== undefined && section.saved.length === 0;

function load(section, position) {
  const { target, url, param, saved } = section;
  const values = param ? { [param]: saved } : {};
  if ("all" in target.dataset) values.all = true;
  if (position) {
    values.lat = position.coords.latitude;
    values.lon = position.coords.longitude;
  }
  htmx.ajax("GET", url, { target, values });
}

function showNone(section) {
  if ("hideEmpty" in section.target.dataset) {
    section.target.closest("section").hidden = true;
  } else {
    section.target.innerHTML = section.none;
  }
}

for (const section of SECTIONS) {
  const { target } = section;
  if (empty(section)) showNone(section);
  else if (!section.position) load(section, null);
  // On the home page, open the arrivals right away: they're why you come
  // here. On afterSettle, not afterSwap: before it, htmx hasn't wired up
  // the new button yet, and the click would mark it open without asking
  // for the arrivals
  if (!("all" in target.dataset)) {
    target.addEventListener("htmx:afterSettle", (event) => {
      if (event.detail.target !== target) return;
      target.querySelector(".stop[aria-expanded='false']")?.click();
    });
  }
}

const waiting = SECTIONS.filter((section) => section.position && !empty(section));
if (waiting.length > 0) {
  // Only once: a late location after the timeout must not ask again
  let asked = false;
  const once = (position) => {
    if (asked) return;
    asked = true;
    for (const section of waiting) {
      // Without a place there's no "near you", but a favorite line still
      // shows (its first stop)
      if (section.id === "closest" && !position) section.target.innerHTML = section.none;
      else load(section, position);
    }
  };
  // Brave on a desktop may never answer, as on the map
  setTimeout(() => once(null), 5000);
  if (navigator.geolocation) {
    navigator.geolocation.getCurrentPosition(once, () => once(null), {
      timeout: 5000,
      maximumAge: 300000,
    });
  } else {
    once(null);
  }
}

// The names of your places ("Casa"). The server sends each card with its
// stop's name; the name you gave it goes on top, the stop's under it
const shortcuts = document.getElementById("shortcuts");

function showNames() {
  for (const card of shortcuts.querySelectorAll(".shortcut[data-stop-id]")) {
    const name = Favorites.name(card.dataset.stopId);
    const stopName = card.querySelector(".shortcut-stop");
    card.querySelector(".shortcut-name").textContent = name ?? stopName.textContent;
    stopName.hidden = name === null;
  }
}

// ✎ opens a small form under the card; Enter or "Guardar" keeps the name,
// an empty one goes back to the stop's name. Built with the DOM, not HTML:
// the name is the user's text
function openRename(button) {
  const card = button.closest(".shortcut");
  card.querySelector(".rename-form")?.remove();
  const form = document.createElement("form");
  form.className = "rename-form";
  const label = document.createElement("label");
  label.textContent = "Nombre";
  const input = document.createElement("input");
  input.maxLength = Favorites.MAX_NAME;
  input.placeholder = "Ej: Casa";
  input.value = Favorites.name(card.dataset.stopId) ?? "";
  label.append(input);
  const save = document.createElement("button");
  save.type = "submit";
  save.textContent = "Guardar";
  form.append(label, save);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    Favorites.setName(card.dataset.stopId, input.value);
    closeRename(button);
    showNames();
  });
  form.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      closeRename(button);
    }
  });
  card.append(form);
  button.setAttribute("aria-expanded", "true");
  input.focus();
}

function closeRename(button) {
  button.closest(".shortcut").querySelector(".rename-form")?.remove();
  button.setAttribute("aria-expanded", "false");
  button.focus();
}

if (shortcuts) {
  shortcuts.addEventListener("htmx:afterSwap", showNames);
  shortcuts.addEventListener("click", (event) => {
    const button = event.target.closest(".rename");
    if (!button) return;
    if (button.getAttribute("aria-expanded") === "true") closeRename(button);
    else openRename(button);
  });
}
