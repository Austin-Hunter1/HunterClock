"use strict";

/* The "How the clock works" page. All of it can be read without this file:
   here are only the try-it dial, the open-everything button and printing. */

(() => {
const { angleToDistance, distanceToAngle, handPath } = window.clockui;
const $ = (id) => document.getElementById(id);

/* ---- the try-it dial ---------------------------------------------------- */

const range = $("try-range");

function show(km, deg) {
  const whole = (n) => Math.round(n).toLocaleString("en-US");
  const near = km < 1.05;
  const size = (n) => (n < 9.95 ? n.toFixed(1) : whole(n));
  $("try-hand").setAttribute("d", handPath(155, deg, 90));
  $("try-km").textContent = near
    ? "Home (1 km or less)" : `${size(km)} km (${size(km / 1.609344)} miles)`;
  $("try-deg").textContent = `Hand at ${deg.toFixed(1)} degrees`;
  range.setAttribute("aria-valuetext", `${$("try-km").textContent}. ${$("try-deg").textContent}.`);
}

range.addEventListener("input", () => {
  const deg = Number(range.value);
  show(angleToDistance(deg), deg);
});
for (const button of document.querySelectorAll("[data-km]")) {
  button.addEventListener("click", () => {
    const km = Number(button.dataset.km);
    range.value = distanceToAngle(km);
    show(km, distanceToAngle(km));
  });
}
$("try-controls").hidden = false;
show(1106.7, distanceToAngle(1106.7));

/* ---- the deeper sections ------------------------------------------------ */

const deeper = [...document.querySelectorAll("details")];
const all = $("open-all");

function label() {
  const open = deeper.every((d) => d.open);
  all.textContent = open ? "Close every “Go deeper”" : "Open every “Go deeper”";
  return open;
}
all.addEventListener("click", () => {
  const open = !label();
  for (const d of deeper) d.open = open;
  label();
});
for (const d of deeper) d.addEventListener("toggle", label);
all.hidden = false;

/* On paper there is nothing to click, so print everything. */
let closed = [];
window.addEventListener("beforeprint", () => {
  closed = deeper.filter((d) => !d.open);
  for (const d of closed) d.open = true;
});
window.addEventListener("afterprint", () => { for (const d of closed) d.open = false; });
})();
