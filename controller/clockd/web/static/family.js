"use strict";

/* The family page: a dial, a globe, and one-hand-at-a-time zeroing.
   Uses the drawing helpers in app.js and the globe in globe.js, but has its
   own feed (/family/ws, then polling), which needs no password and carries
   much less than the admin one. */

(() => {
const { svgEl, handPath, distanceToAngle } = window.clockui;
const $ = (id) => document.getElementById(id);
const setText = (node, text) => { if (node.textContent !== text) node.textContent = text; };

let latest = null;
let latestAt = 0;      // performance.now() when it arrived

/* ---- words -------------------------------------------------------------- */

function ago(seconds) {
  const say = (n, unit) => `${n} ${unit}${n === 1 ? "" : "s"} ago`;
  if (seconds < 90) return "just now";
  if (seconds < 5400) return say(Math.round(seconds / 60), "minute");
  if (seconds < 129600) return say(Math.round(seconds / 3600), "hour");
  return say(Math.round(seconds / 86400), "day");
}

const ageNow = (p) => p.age_s + (performance.now() - latestAt) / 1000;
const tagOf = (p) => p.name.slice(0, 2);   // "El" and "Ev": one letter is not enough

/* Black or white, whichever reads better on this person's colour. */
function inkOn(color) {
  const m = /^#([0-9a-f]{6})$/i.exec(color);
  if (!m) return "#fff";
  const v = parseInt(m[1], 16);
  const [r, g, b] = [v >> 16, (v >> 8) & 255, v & 255]
    .map((c) => { c /= 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.179 ? "#000" : "#fff";
}

function makeTag(p) {
  const tag = document.createElement("span");
  tag.className = "tag";
  tag.setAttribute("aria-hidden", "true");
  tag.textContent = tagOf(p);
  tag.style.background = p.color;
  tag.style.color = inkOn(p.color);
  return tag;
}

/* ---- the lists ---------------------------------------------------------- */

/* Rows are made once and then updated in place, so a button keeps its focus
   and a screen reader its position while the page refreshes underneath. */
function peopleList(root, onShow) {
  const rows = new Map();
  return (people) => {
    for (const p of people) {
      let row = rows.get(p.slug);
      if (!row) {
        const li = document.createElement("li");
        const words = document.createElement("div");
        const part = (cls) => {
          const span = document.createElement("span");
          span.className = cls;
          words.append(span, " ");
          return span;
        };
        row = { li, who: part("who"), where: part("where"), when: part("when"), flag: part("flag") };
        setText(row.who, p.name);
        li.append(makeTag(p), words);
        if (onShow) {
          row.show = document.createElement("button");
          row.show.type = "button";
          row.show.textContent = "Show";
          row.show.setAttribute("aria-label", `Show ${p.name} on the globe`);
          row.show.addEventListener("click", () => onShow(p.slug));
          li.append(row.show);
        }
        root.append(li);
        rows.set(p.slug, row);
      }
      const unknown = p.state === "unknown";
      row.li.classList.toggle("old", unknown || p.state === "stale");
      setText(row.where, unknown ? "No location yet" : p.text);
      setText(row.when, unknown ? "Never seen" : `Seen ${ago(ageNow(p))}`);
      const flag = p.pretend ? "Test location, not real" : p.state === "stale" ? "Old location, may be wrong now" : "";
      setText(row.flag, flag);
      row.flag.hidden = !flag;
      if (row.show) row.show.hidden = p.lat === null;
    }
  };
}

const drawPeople = peopleList($("people-list"));
const drawGlobeList = peopleList($("globe-list"), (slug) => {
  const p = latest.people.find((x) => x.slug === slug);
  if (p && p.lat !== null && globe) globe.flyTo(p.lon, p.lat, Math.max(globe.zoom, 3));
});

/* ---- the dial ----------------------------------------------------------- */

const RIM = 172, TAG_R = 216, TAG_SIZE = 22, TAG_GAP = 12.5, HAND_GAP = 5;
let dialHands = null;

/* app.js draws round (230, 230); this dial is wider, for the name tags. */
const at = (radius, deg) => window.clockui.polar(radius, deg);

function buildDial() {
  const svg = svgEl("svg", {
    viewBox: "-12 -12 484 484", role: "img",
    "aria-label": "Clock dial with one hand per person. The list beside it says the same thing in words.",
  });
  svg.append(svgEl("circle", { cx: 230, cy: 230, r: RIM, fill: "var(--dial)", stroke: "var(--brass)", "stroke-width": 5 }));
  for (let deg = 0; deg < 360; deg += 6) {
    const [x1, y1] = at(RIM - 5, deg);
    const [x2, y2] = at(RIM - (deg % 30 ? 10 : 16), deg);
    svg.append(svgEl("line", { x1, y1, x2, y2, stroke: "var(--edge)", "stroke-width": deg % 30 ? 1 : 2.5 }));
  }
  dialHands = svgEl("g", {});
  svg.append(dialHands);
  const marks = [[1, "HOME", 143], [10, "10 km", 128], [100, "100 km", 143], [1000, "1,000 km", 116], [10000, "10,000 km", 122]];
  for (const [km, label, radius] of marks) {
    const [x, y] = at(radius, distanceToAngle(km));
    svg.append(svgEl("text", {
      x, y, "text-anchor": "middle", "dominant-baseline": "central", "font-size": km === 1 ? 21 : 16,
      fill: "var(--ink)", stroke: "var(--dial)", "stroke-width": 4, "paint-order": "stroke",
    }, label));
  }
  $("fam-dial").replaceChildren(svg);
}

/* Slide things round the dial until they are `min` degrees apart, keeping
   their order. Used for the tags, and more gently for the hands: with everyone
   at home, six hands at exactly 12 would look like one. */
function spread(items, key, min) {
  for (let pass = 0; pass < 80; pass += 1) {
    let moved = false;
    for (let i = 0; i < items.length && items.length > 1; i += 1) {
      const a = items[i], b = items[(i + 1) % items.length];
      let gap = b[key] - a[key];
      if (i === items.length - 1) gap += 360;
      if (gap < min - 0.01) {
        const push = (min - gap) / 2;
        a[key] -= push;
        b[key] += push;
        moved = true;
      }
    }
    if (!moved) break;
  }
}

function drawDial(people) {
  const items = people.filter((p) => p.angle_deg !== null)
    .map((p) => ({ p, deg: p.angle_deg % 360 }))
    .sort((a, b) => a.deg - b.deg || a.p.level - b.p.level);
  for (const item of items) item.tag = item.hand = item.deg;
  spread(items, "tag", TAG_GAP);
  spread(items, "hand", HAND_GAP);
  dialHands.replaceChildren();
  // Longest first, so a short hand lying on a long one can still be seen.
  for (const { p, hand } of [...items].sort((a, b) => b.p.level - a.p.level)) {
    const old = p.state === "stale";
    dialHands.append(svgEl("path", {
      d: handPath(70 + 11 * p.level, hand, 24), fill: p.color, "fill-opacity": old ? 0.35 : 1,
      stroke: "var(--ink)", "stroke-width": old ? 2 : 1, "stroke-dasharray": old ? "5 4" : "none",
    }));
  }
  dialHands.append(svgEl("circle", { cx: 230, cy: 230, r: 13, fill: "var(--brass)", stroke: "var(--ink)" }));
  for (const { p, deg, tag } of items) {
    const old = p.state === "stale";
    const [x1, y1] = at(RIM - 2, deg);
    const [x, y] = at(TAG_R, tag);
    dialHands.append(
      svgEl("line", { x1, y1, x2: x, y2: y, stroke: p.color, "stroke-width": 3 }),
      svgEl("circle", {
        cx: x, cy: y, r: TAG_SIZE, fill: p.color, stroke: "var(--ink)", "stroke-width": 2,
        "stroke-dasharray": old ? "5 4" : "none",
      }),
      svgEl("text", {
        x, y, "text-anchor": "middle", "dominant-baseline": "central", "font-size": 20, fill: inkOn(p.color),
      }, tagOf(p)),
    );
  }
}

/* ---- the globe ---------------------------------------------------------- */

let globe = null;     // made the first time the tab opens: it loads a big map

const globeState = (state) => ({
  home: state.home,
  people: state.people.map((p) => ({ ...p, stale: p.state === "stale" })),
});

function openGlobe() {
  if (!globe) {
    globe = window.makeGlobe($("fam-globe"), {
      note: $("globe-note"),
      describe: (p) => `${p.name}: ${p.text}, seen ${ago(ageNow(p))}`,
    });
  }
  if (latest) globe.update(globeState(latest));
}

$("zoom-in").addEventListener("click", () => globe.zoomBy(1.5));
$("zoom-out").addEventListener("click", () => globe.zoomBy(1 / 1.5));
$("zoom-home").addEventListener("click", () => globe.home(1));
$("fam-globe").addEventListener("keydown", (event) => {
  const act = {
    ArrowLeft: () => globe.turn(15, 0), ArrowRight: () => globe.turn(-15, 0),
    ArrowUp: () => globe.turn(0, -15), ArrowDown: () => globe.turn(0, 15),
    "+": () => globe.zoomBy(1.5), "=": () => globe.zoomBy(1.5), "-": () => globe.zoomBy(1 / 1.5),
    h: () => globe.home(1), H: () => globe.home(1),
  }[event.key];
  if (!act || event.ctrlKey || event.metaKey || event.altKey) return;
  event.preventDefault();
  act();
});
window.addEventListener("resize", () => { if (globe && !$("panel-globe").hidden) globe.render(); });

/* ---- the portraits ------------------------------------------------------ */

const portraits = new Map();
let playVideos = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function makePortrait(p) {
  const li = document.createElement("li");
  const screen = document.createElement("div");
  screen.className = "screen";
  const name = document.createElement("span");
  name.className = "who";
  name.textContent = p.name;
  const where = document.createElement("span");
  where.className = "where";
  const when = document.createElement("span");
  when.className = "when";
  const flag = document.createElement("span");
  flag.className = "flag";
  screen.append(makeTag(p), name);
  li.append(screen, " ", where, " ", when, " ", flag);
  $("portraits").append(li);
  return { li, screen, where, when, flag, video: null, version: null };
}

function setVideo(item, p) {
  if (item.version === p.video) return;
  item.version = p.video;
  if (item.video) item.video.remove();
  item.video = null;
  if (p.video === null) return;
  const video = document.createElement("video");
  // Muted and inline, or phones refuse to start it or fill the screen with it.
  video.muted = video.loop = video.playsInline = video.disablePictureInPicture = true;
  video.preload = "none";
  video.setAttribute("aria-label", `Video portrait of ${p.name}`);
  video.poster = `/family/video/${p.slug}.jpg?v=${p.video}`;
  video.src = `/family/video/${p.slug}.mp4?v=${p.video}`;
  item.screen.prepend(video);
  item.video = video;
}

function drawPortraits(people) {
  for (const p of people) {
    if (!portraits.has(p.slug)) portraits.set(p.slug, makePortrait(p));
    const item = portraits.get(p.slug);
    const unknown = p.state === "unknown";
    setVideo(item, p);
    item.li.classList.toggle("old", unknown || p.state === "stale");
    setText(item.where, unknown ? "No location yet" : p.text);
    setText(item.when, unknown ? "Never seen" : `Seen ${ago(ageNow(p))}`);
    setText(item.flag, p.pretend ? "Test location, not real" : p.state === "stale" ? "Old location" : "");
    item.flag.hidden = !item.flag.textContent;
  }
  const any = people.some((p) => p.video !== null);
  $("videos-none").hidden = any;
  $("videos-play").hidden = !any;
  runVideos();
}

/* Play only what can be seen. */
function runVideos() {
  const run = playVideos && !$("panel-videos").hidden && !document.hidden;
  setText($("videos-play"), playVideos ? "Pause videos" : "Play videos");
  for (const { video } of portraits.values()) {
    if (!video) continue;
    if (!run) { video.pause(); continue; }
    if (!video.paused) continue;
    video.play().catch((error) => {
      // An iPhone in Low Power Mode will not start one until a button is pressed.
      if (error.name !== "NotAllowedError") return;
      playVideos = false;
      runVideos();
    });
  }
}

$("videos-play").addEventListener("click", () => { playVideos = !playVideos; runVideos(); });

/* ---- tabs --------------------------------------------------------------- */

const TABS = ["people", "globe", "videos", "zero"];

function openTab(name, focus) {
  for (const key of TABS) {
    const on = key === name;
    const tab = $("tab-" + key);
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    $("panel-" + key).hidden = !on;
    if (on && focus) tab.focus();
  }
  if (name === "globe") openGlobe();
  if (name === "zero") checkSession();
  if (name === "videos" && latest) drawPortraits(latest.people);
  runVideos();
}

for (const [i, key] of TABS.entries()) {
  const tab = $("tab-" + key);
  tab.addEventListener("click", () => {
    history.replaceState(null, "", "#" + key);
    openTab(key);
  });
  tab.addEventListener("keydown", (event) => {
    const to = { ArrowRight: i + 1, ArrowLeft: i + TABS.length - 1, Home: 0, End: TABS.length - 1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    const next = TABS[to % TABS.length];
    history.replaceState(null, "", "#" + next);
    openTab(next, true);
  });
}
window.addEventListener("hashchange", () => {
  const name = location.hash.slice(1);
  if (TABS.includes(name)) openTab(name);
});

/* ---- zeroing ------------------------------------------------------------ */

let step = "pick";        // pin, pick, hand or done
let unlocked = false;
let chosen = null;        // slug
let busy = false;
let gone = "";            // why zeroing is unavailable, or ""

function fail(message) {
  setText($("zero-error"), message || "");
  $("zero-error").hidden = !message;
}

async function send(path, body) {
  let response;
  try {
    response = await fetch("/family/api/" + path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Clock-Family": "1" },
      body: JSON.stringify(body || {}),
    });
  } catch {
    throw new Error("Cannot reach the clock. Check that you are on the home WiFi.");
  }
  if (response.ok) return response.json();
  const data = await response.json().catch(() => ({}));
  const error = new Error(typeof data.detail === "string" ? data.detail : "That did not work.");
  error.status = response.status;
  throw error;
}

/* One motor command at a time. STOP does not come through here. */
async function act(path, body) {
  if (busy) return null;
  busy = true;
  fail("");
  try {
    return await send(path, body);
  } catch (error) {
    if (error.status === 401 && path !== "zero/unlock") {
      unlocked = false;
      showStep("pin", true);
      fail("The PIN has timed out. Enter it again to carry on.");
    } else {
      fail(error.message);
    }
    return null;
  } finally {
    busy = false;
  }
}

function showStep(next, focus) {
  step = next;
  renderZero();
  const title = $({ pin: "pin-title", pick: "pick-title", hand: "hand-title", done: "done-title" }[next]);
  if (focus && !gone) {
    title.focus({ preventScroll: true });
    title.scrollIntoView({ block: "start" });   // brings the arrows up on a phone
  }
}

async function checkSession() {
  try {
    const response = await fetch("/family/api/zero/session", { cache: "no-store" });
    if (!response.ok) return;
    unlocked = (await response.json()).unlocked;
  } catch { return; }
  if (!unlocked) step = "pin"; else if (step === "pin") step = "pick";
  renderZero();
}

const person = () => latest && latest.people.find((p) => p.slug === chosen);

function renderZero() {
  if (!latest) return;
  gone = {
    off: "Setting the hands is switched off on this clock.",
    "no-pin": "Setting the hands is switched off until a family PIN has been chosen. Ask whoever looks after the clock.",
  }[latest.zeroing] || (latest.motors_connected ? "" :
    "The clock's motors are not connected right now, so the hands cannot be moved. " +
    "The other tabs still work. This page will wake up by itself when the motors are back.");
  setText($("zero-off"), gone);
  $("zero-off").hidden = !gone;
  for (const key of ["pin", "pick", "hand", "done"]) $("zero-" + key).hidden = !!gone || key !== step;
  if (gone) {
    fail("");
    if ($("sure").open) $("sure").close();
  }

  const list = $("pick-list");
  for (const p of latest.people.filter((x) => x.enabled)) {
    let button = list.querySelector(`[data-slug="${CSS.escape(p.slug)}"]`);
    if (!button) {
      button = document.createElement("button");
      button.type = "button";
      button.dataset.slug = p.slug;
      const words = document.createElement("span");
      words.append(p.name, document.createElement("small"));
      button.append(makeTag(p), words);
      button.addEventListener("click", () => {
        chosen = p.slug;
        fail("");
        setText($("hand-title"), `${p.name}'s hand`);
        setText($("hand-status"), "Forward is the way a clock turns.");
        showStep("hand", true);
      });
      list.append(button);
    }
    setText(button.querySelector("small"), p.hand_set ? "Already set" : "Needs setting");
  }
}

$("zero-pin").addEventListener("submit", async (event) => {
  event.preventDefault();
  const ok = await act("zero/unlock", { pin: $("pin").value });
  $("pin").value = "";
  if (ok) { unlocked = true; showStep("pick", true); } else $("pin").focus();
});

$("zero-lock").addEventListener("click", async () => {
  if (latest.zeroing === "pin" && await act("zero/lock")) { unlocked = false; showStep("pin", true); return; }
  if (latest.zeroing === "open") openTab("people", true);
});

for (const button of document.querySelectorAll("[data-deg]")) {
  button.addEventListener("click", async () => {
    const degrees = Number(button.dataset.deg);
    if (await act("zero/nudge", { person: chosen, degrees })) {
      const size = Math.abs(degrees);
      setText($("hand-status"), `Moved ${degrees > 0 ? "forward" : "back"} ${size} degree${size === 1 ? "" : "s"}.`);
    }
  });
}

$("hand-back").addEventListener("click", () => { fail(""); showStep("pick", true); });

$("at-twelve").addEventListener("click", () => {
  setText($("sure-text"), `Is ${person().name}'s hand pointing straight up at 12?`);
  $("sure").showModal();
});
$("sure-no").addEventListener("click", () => $("sure").close());
$("sure-yes").addEventListener("click", async () => {
  $("sure").close();
  if (!await act("zero/set", { person: chosen })) return;
  const p = person();
  setText($("done-title"), `${p.name}'s hand is set`);
  setText($("done-text"), p.angle_deg === null
    ? `It will start moving when the clock learns where ${p.name} is.`
    : `It stays at 12 for now. Press the second button to send it to where ${p.name} is.`);
  setText($("done-go"), `Move it to where ${p.name} is`);
  $("done-go").hidden = p.angle_deg === null;
  showStep("done", true);
});

$("done-next").addEventListener("click", () => { fail(""); showStep("pick", true); });
$("done-go").addEventListener("click", async () => {
  const result = await act("zero/go", { person: chosen });
  if (result) {
    setText($("done-title"), result.moved
      ? `${person().name}'s hand is on its way` : `${person().name}'s hand is already in the right place`);
    $("done-go").hidden = true;
    $("done-title").focus();
  }
});

$("stop").addEventListener("click", async () => {
  try {
    await send("stop");
    fail("STOP sent. The hands have been told to stop.");
  } catch (error) { fail(error.message); }
});

/* ---- live updates ------------------------------------------------------- */

const LOST_AFTER_MS = 15000;
let socket = null;
let pollTimer = null;
let refused = false;
const last = new Map();      // slug -> what was last announced

function receive(state) {
  latest = state;
  latestAt = performance.now();
  refused = false;
  render();
  announce(state.people);
}

/* Speak only when somebody arrives, leaves or drops out, not every kilometre. */
function announce(people) {
  const news = [];
  for (const p of people) {
    const key = p.state + "|" + (p.place || "");
    if (last.has(p.slug) && last.get(p.slug) !== key) {
      news.push(`${p.name}: ${p.state === "unknown" ? "no location" : p.text}${p.state === "stale" ? ", old location" : ""}.`);
    }
    last.set(p.slug, key);
  }
  if (news.length) $("news").textContent = news.join(" ");
}

function render() {
  if (!latest) return;
  drawPeople(latest.people);
  drawGlobeList(latest.people);
  drawDial(latest.people);
  $("quiet").hidden = !latest.locations_quiet;

  const unset = latest.people.filter((p) => p.enabled && !p.hand_set).map((p) => p.name);
  const note = !latest.motors_connected
    ? "The real clock's motors are not connected, so its hands may not match this page. The locations here are still right."
    : unset.length ? `On the real clock, these hands have not been set and may point the wrong way: ${unset.join(", ")}.` : "";
  setText($("hands-note"), note);
  $("hands-note").hidden = !note;

  if (globe && !$("panel-globe").hidden) globe.update(globeState(latest));
  if (!$("panel-videos").hidden) drawPortraits(latest.people);
  if (!$("panel-zero").hidden) renderZero();
}

function renderFeed() {
  const lost = !latest || performance.now() - latestAt > LOST_AFTER_MS;
  const feed = $("feed");
  feed.classList.toggle("lost", lost && (!!latest || refused));
  if (!lost) { setText(feed, "Live"); return; }
  if (refused) { setText(feed, "This page only works on the home WiFi."); return; }
  if (!latest) { setText(feed, "Connecting to the clock…"); return; }
  const when = new Date(latest.at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  setText(feed, `Cannot reach the clock. Showing locations from ${when}.`);
}

async function poll() {
  try {
    const response = await fetch("/family/api/state", { cache: "no-store" });
    if (response.ok) receive(await response.json());
    else if (response.status === 403) refused = true;
  } catch { /* renderFeed says so once it has gone on long enough */ }
  renderFeed();
}

/* Poll until a socket is actually delivering, and again whenever it is not. */
function startPolling() {
  if (pollTimer) return;
  poll();
  pollTimer = setInterval(poll, 5000);
}

function connect() {
  const scheme = location.protocol === "https:" ? "wss://" : "ws://";
  try { socket = new WebSocket(scheme + location.host + "/family/ws"); } catch { return; }
  socket.onmessage = (event) => {
    clearInterval(pollTimer);
    pollTimer = null;
    receive(JSON.parse(event.data));
    renderFeed();
  };
  socket.onclose = () => {
    startPolling();
    setTimeout(connect, 20000);
  };
}

/* A socket can go silent without closing, e.g. when a phone changes WiFi. */
setInterval(() => {
  if (latest && performance.now() - latestAt > LOST_AFTER_MS) startPolling();
  renderFeed();
}, 5000);
document.addEventListener("visibilitychange", () => { runVideos(); if (!document.hidden) poll(); });

buildDial();
startPolling();
connect();
openTab(TABS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "people");
})();
