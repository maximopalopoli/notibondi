// The sheet of a full-screen map page (stops.html, route.html): the list
// over the map, at one of three heights. The handle goes peek → half →
// full → peek; the CSS does the rest from data-height. On a computer the
// sheet is a side panel and the handle is hidden.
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

  // A stop's panel (#detail, base.html; ui.js opens it) goes inside the
  // sheet, and the CSS hides the list while it's open: one panel, not one
  // over the other. Back to the list, it's where you left it
  const detail = document.getElementById("detail");
  let listScroll = 0;
  function detailShown() {
    if (sheet.dataset.height === "peek") show("half");
  }
  if (detail) {
    sheet.append(detail);
    if (!detail.hidden) detailShown();
    new MutationObserver(() => {
      if (detail.hidden) {
        sheet.scrollTop = listScroll;
      } else {
        listScroll = sheet.scrollTop;
        sheet.scrollTop = 0;
        detailShown();
      }
    }).observe(detail, { attributes: true, attributeFilter: ["hidden"] });
  }

  return { show, covered, height: () => sheet.dataset.height };
})();
