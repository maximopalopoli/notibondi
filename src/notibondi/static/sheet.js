// The sheet of a full-screen map page (stops.html): the list over the map,
// at one of three heights. The handle goes peek → half → full → peek; the
// CSS does the rest from data-height. On a computer the sheet is a side
// panel and the handle is hidden, so this does nothing there.
// Sheet.show(height) lets stops_map.js open it (a new list) or lower it
// (a line's buses, to see them on the map).

const Sheet = (() => {
  const sheet = document.getElementById("sheet");
  const handle = sheet.querySelector(".handle");
  const NEXT = { peek: "half", half: "full", full: "peek" };
  const LABEL = {
    peek: "Agrandar la lista",
    half: "Agrandar la lista",
    full: "Achicar la lista",
  };

  function show(height) {
    sheet.dataset.height = height;
    handle.setAttribute("aria-label", LABEL[height]);
    // Only the sheet scrolls: back to its top when it shrinks to peek
    if (height === "peek") sheet.scrollTop = 0;
  }

  handle.addEventListener("click", () => show(NEXT[sheet.dataset.height] ?? "half"));
  show(sheet.dataset.height);

  // How much of the map the sheet covers from below, for the map to keep
  // what it fits inside what you can see. 0 on a computer (side panel)
  function covered() {
    if (matchMedia("(min-width: 48rem)").matches) return 0;
    const map = document.getElementById(sheet.dataset.map).getBoundingClientRect();
    return Math.max(0, map.bottom - sheet.getBoundingClientRect().top);
  }

  return { show, covered, height: () => sheet.dataset.height };
})();
