"use strict";

/* The globe, shared by the admin Globe page and the family page.

   makeGlobe(holder, options) draws into `holder` and returns
   { update, flyTo, home, zoomBy, turn, render }. It needs d3 and topojson
   loaded first; without them it says so in options.note and does nothing.

   options.note      element for "3 people are on the far side" messages
   options.describe  (person) => tooltip text
   options.want      { arcs, rivers, relief }: functions returning booleans

   update() takes { home: {lat, lon}, people: [{slug, name, color, lat, lon,
   stale}] }; anybody without a position is left off. */

function makeGlobe(holder, options) {
const note = options.note;
const describe = options.describe || ((p) => p.name);
const yes = () => true;
const want = Object.assign({ arcs: yes, rivers: yes, relief: yes }, options.want);

if (!window.d3 || !window.topojson) {
  note.textContent = "The globe needs d3, which did not load from this clock. " +
    "Everything else on this page still works.";
}

const SIZE = 600;            // viewBox units; the SVG scales to the card
const BASE = SIZE / 2 - 8;   // globe radius at zoom 1
let zoom = 1;
let rotation = [93.5, -45, 0];  // replaced by home on the first state
let centred = false;
let latest = null;
let land = null;
let borders = null;
let states = null;
let rivers = null;        // cumulative by scalerank: rivers[r] holds ranks 1..r
let lakes = null;         // cumulative by area, one entry per zoom band
let flight = null;

const LAKE_CUTS = [10000, 4000, 1500, 400, 0];

const d3 = window.d3;
const projection = d3 ? d3.geoOrthographic().translate([SIZE / 2, SIZE / 2]).clipAngle(90).precision(0.4) : null;
const path = d3 ? d3.geoPath(projection) : null;

// Appended before the SVG so it paints behind it.
const canvas = d3 ? holder.appendChild(document.createElement("canvas")) : null;
const cctx = canvas ? canvas.getContext("2d") : null;

let svg, gOcean, gGrat, gLand, gRivers, gLakes, gStates, gBorders, gArcs, gHome, gPins;
if (d3) {
  svg = d3.select(holder).append("svg").attr("viewBox", `0 0 ${SIZE} ${SIZE}`);
  gOcean = svg.append("path").attr("class", "ocean");
  gGrat = svg.append("path").attr("class", "graticule").datum(d3.geoGraticule10());
  gLand = svg.append("path").attr("class", "land");
  gRivers = svg.append("path").attr("class", "rivers");
  // Above the rivers so a lake covers the centre lines Natural Earth draws
  // across it, and below the state lines, which legitimately run through the
  // Great Lakes.
  gLakes = svg.append("path").attr("class", "lakes");
  gStates = svg.append("path").attr("class", "states");
  gBorders = svg.append("path").attr("class", "borders");
  gArcs = svg.append("g");
  gHome = svg.append("g");
  gPins = svg.append("g");

  // Natural Earth 1:50m, served by the clock rather than fetched from a CDN:
  // the UI has no other outside dependency, and a clock on a house network
  // with no route out should still draw its own map. The same file carries
  // coastlines and country borders, so one request gets both.
  d3.json("/static/vendor/world-50m.json")
    .then((topo) => {
      land = topojson.feature(topo, topo.objects.land);
      // mesh() with the "are these two different countries" filter draws each
      // internal border once instead of twice, which matters at 50m: drawn
      // twice they double in weight and look like coastlines.
      borders = topojson.mesh(topo, topo.objects.countries, (a, b) => a !== b);
      render();
    })
    .catch(() => { note.textContent = "Could not load the map; positions are still shown."; });

  // US state lines, so "Caleb is in Illinois" is readable rather than a dot
  // in the middle of a continent. Everybody on this clock is in the States;
  // a worldwide admin-1 set is several megabytes for borders nobody here
  // would recognise. Loaded separately so a failure costs the states and
  // not the coastline.
  d3.json("/static/vendor/us-states-10m.json")
    .then((topo) => {
      states = topojson.mesh(topo, topo.objects.states, (a, b) => a !== b);
      render();
    })
    .catch(() => { /* the map is still useful without them */ });

  // Natural Earth rivers and lake centre lines, 1:50m, trimmed to the two
  // fields the globe uses: "r" is Natural Earth's scalerank, 1 for the
  // Mississippi and 6 for a creek. Everything is bucketed once on load, so a
  // zoom change picks an array rather than filtering 461 features per frame.
  d3.json("/static/vendor/rivers-50m.json")
    .then((geo) => {
      rivers = [];
      for (let r = 1; r <= 6; r += 1) {
        rivers[r] = {
          type: "FeatureCollection",
          features: geo.features.filter((f) => (f.properties.r || 6) <= r),
        };
      }
      render();
    })
    .catch(() => { /* ditto */ });

  // Natural Earth 50m lakes. The land polygon in world-50m.json carries no
  // lakes at all -- it has two interior rings in the whole world -- so
  // without this there is no Lake Michigan, only the state lines tracing
  // where its shore would be.
  //
  // Bucketed by measured area, not by Natural Earth's scalerank, which puts
  // Keuka Lake and Shasta Lake in its top tier and leaves Lake Superior out
  // of it. LAKE_CUTS is in square kilometres, biggest first, one per zoom
  // band; the file is already sorted largest first.
  d3.json("/static/vendor/lakes-50m.json")
    .then((geo) => {
      lakes = LAKE_CUTS.map((cut) => ({
        type: "FeatureCollection",
        features: geo.features.filter((f) => f.properties.a >= cut),
      }));
      render();
    })
    .catch(() => { /* ditto */ });

  loadRelief();

  // Drag spins the globe; the amount scales with zoom so the point under the
  // finger roughly stays under the finger.
  svg.call(d3.drag().on("start", () => { flight = null; }).on("drag", (event) => {
    const k = 90 / (BASE * zoom);
    rotation = [rotation[0] + event.dx * k, Math.max(-90, Math.min(90, rotation[1] - event.dy * k)), 0];
    render();
  }));
  svg.on("wheel", (event) => {
    event.preventDefault();
    zoom = Math.max(0.8, Math.min(12, zoom * Math.exp(-event.deltaY * 0.0015)));
    render();
  }, { passive: false });

  // Two-finger pinch on phones.
  let pinch = null;
  holder.addEventListener("touchmove", (event) => {
    if (event.touches.length !== 2) { pinch = null; return; }
    const [a, b] = event.touches;
    const d = Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
    if (pinch) zoom = Math.max(0.8, Math.min(12, zoom * d / pinch));
    pinch = d;
    render();
  }, { passive: true });
  holder.addEventListener("touchend", () => { pinch = null; });
}

function flyTo(lon, lat, toZoom) {
  if (!d3) return;
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) {
    flight = null;
    rotation = [-lon, -lat, 0];
    zoom = toZoom ?? zoom;
    render();
    return;
  }
  const start = rotation.slice();
  const end = [-lon, -lat, 0];
  // Take the short way round in longitude.
  let dLon = ((end[0] - start[0] + 540) % 360) - 180;
  const z0 = zoom, z1 = toZoom ?? zoom;
  const t0 = performance.now(), ms = 900;
  const token = {};
  flight = token;
  const step = (now) => {
    if (flight !== token) return;
    const t = Math.min(1, (now - t0) / ms);
    const e = d3.easeCubicInOut(t);
    rotation = [start[0] + dLon * e, start[1] + (end[1] - start[1]) * e, 0];
    zoom = z0 + (z1 - z0) * e;
    render();
    if (t < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

// ---------------------------------------------------------------- relief
// Natural Earth's SR_50M shaded relief, downsampled from 10800x5400 to
// 4096x2048 greyscale JPEG (459 KB, about 11 pixels per degree). It is an
// equirectangular image and the globe is orthographic, so every frame is an
// inverse projection: for each pixel of the disc, work out which latitude and
// longitude it shows, then read that spot out of the image.
const RELIEF_DRAFT = 220;   // while dragging or zooming

// Once it settles, draw at the screen's real pixels rather than the 600-unit
// viewBox: on a 2x display the card is about 1400 device pixels across, and a
// 600-pixel canvas stretched over that is visibly soft. Capped so the pass
// stays well under a tenth of a second.
function reliefFull() {
  const want = Math.round((holder.clientWidth || SIZE) * (window.devicePixelRatio || 1));
  return Math.max(SIZE, Math.min(1000, want));
}
let reliefGrey = null;      // one byte per source pixel
let reliefW = 0, reliefH = 0;
let reliefTimer = null;
let reliefKey = null;     // the view the canvas currently holds

// Everything the relief depends on, and nothing else. The people on the globe
// move every poll and the relief does not care, so without this the canvas
// would drop back to the coarse draft once a second and shimmer.
function reliefKeyFor(res) {
  const tint = getComputedStyle(holder).getPropertyValue("--line").trim();
  return `${rotation[0].toFixed(3)}|${rotation[1].toFixed(3)}|${zoom.toFixed(4)}|${res}|${tint}`;
}

function reliefWanted() {
  return !!(want.relief() && reliefGrey && land);
}

function loadRelief() {
  const img = new Image();
  img.onload = () => {
    const off = document.createElement("canvas");
    off.width = img.naturalWidth;
    off.height = img.naturalHeight;
    const octx = off.getContext("2d");
    octx.drawImage(img, 0, 0);
    let rgba;
    try {
      rgba = octx.getImageData(0, 0, off.width, off.height).data;
    } catch {
      return;   // a browser that will not read back the pixels: no relief
    }
    // Keep one channel instead of four: 4.7 MB rather than 19 MB resident,
    // and the source is greyscale so the other three are the same byte.
    reliefGrey = new Uint8Array(off.width * off.height);
    for (let i = 0; i < reliefGrey.length; i += 1) reliefGrey[i] = rgba[i * 4];
    reliefW = off.width;
    reliefH = off.height;
    scheduleRelief();
  };
  img.onerror = () => { /* the flat fills are the fallback */ };
  img.src = "/static/vendor/relief-4096.jpg";
}

// Light theme land is a pale tan, dark theme land a near-black brown. Rather
// than ship two images, the grey is used as a multiplier on whichever one the
// page is showing, so the relief belongs to the theme.
function landTint() {
  const raw = getComputedStyle(holder).getPropertyValue("--line").trim();
  const m = /^#([0-9a-f]{6})$/i.exec(raw);
  if (!m) return [140, 125, 100];
  const v = parseInt(m[1], 16);
  return [(v >> 16) & 255, (v >> 8) & 255, v & 255];
}

function drawRelief(res) {
  if (!reliefWanted()) {
    holder.classList.remove("relief");
    if (canvas) canvas.style.display = "none";
    reliefKey = null;
    return;
  }
  holder.classList.add("relief");
  canvas.style.display = "";
  if (canvas.width !== res) { canvas.width = res; canvas.height = res; }

  const k = BASE * zoom * res / SIZE;
  const c = res / 2;
  const lam0 = -rotation[0] * Math.PI / 180;
  const phi0 = -rotation[1] * Math.PI / 180;
  const sinP = Math.sin(phi0), cosP = Math.cos(phi0);
  const [br, bg, bb] = landTint();

  const frame = cctx.createImageData(res, res);
  const out = frame.data;
  // Only the disc needs visiting. Zoomed in it is bigger than the canvas,
  // so clamp the band to the canvas itself.
  const lo = Math.max(0, Math.floor(c - k)), hi = Math.min(res, Math.ceil(c + k));
  for (let py = lo; py < hi; py += 1) {
    const y = -(py + 0.5 - c) / k;
    const yy = y * y;
    if (yy > 1) continue;
    const half = Math.sqrt(1 - yy) * k;
    const x0 = Math.max(lo, Math.floor(c - half)), x1 = Math.min(hi, Math.ceil(c + half));
    for (let px = x0; px < x1; px += 1) {
      const x = (px + 0.5 - c) / k;
      const rho2 = x * x + yy;
      if (rho2 > 1) continue;
      // Inverse orthographic, Snyder 20-14/20-15 with sin(c) = rho folded in.
      const cosc = Math.sqrt(1 - rho2);
      const phi = Math.asin(cosc * sinP + y * cosP);
      const lam = lam0 + Math.atan2(x, cosc * cosP - y * sinP);
      let u = (lam / (2 * Math.PI) + 0.5) % 1;
      if (u < 0) u += 1;
      // Bilinear, not nearest. Zoomed in, one source pixel covers five on
      // screen, and picking the nearest turns the JPEG's own blocking into a
      // field of grain that reads as noise rather than terrain.
      const fx = u * reliefW - 0.5, fy = (0.5 - phi / Math.PI) * reliefH - 0.5;
      const ix = Math.floor(fx), iy = Math.floor(fy);
      const tx = fx - ix, ty = fy - iy;
      const x0 = ((ix % reliefW) + reliefW) % reliefW;
      const x1b = ((ix + 1) % reliefW + reliefW) % reliefW;
      const y0 = iy < 0 ? 0 : iy > reliefH - 1 ? reliefH - 1 : iy;
      const y1b = iy + 1 < 0 ? 0 : iy + 1 > reliefH - 1 ? reliefH - 1 : iy + 1;
      const r0 = y0 * reliefW, r1 = y1b * reliefW;
      const g = (reliefGrey[r0 + x0] + (reliefGrey[r0 + x1b] - reliefGrey[r0 + x0]) * tx)
        + ((reliefGrey[r1 + x0] + (reliefGrey[r1 + x1b] - reliefGrey[r1 + x0]) * tx)
           - (reliefGrey[r0 + x0] + (reliefGrey[r0 + x1b] - reliefGrey[r0 + x0]) * tx)) * ty;
      // 0.45 at the deepest shadow to 1.3 on a lit slope: enough to see the
      // Rockies without washing the land colour out.
      const f = 0.45 + (g / 255) * 0.85;
      const o = (py * res + px) * 4;
      out[o] = Math.min(255, br * f);
      out[o + 1] = Math.min(255, bg * f);
      out[o + 2] = Math.min(255, bb * f);
      out[o + 3] = 255;
    }
  }

  const shore = gLand.attr("d"), rim = gOcean.attr("d");
  if (!shore || !rim) return;   // an empty path would wipe the frame below

  cctx.clearRect(0, 0, res, res);
  cctx.putImageData(frame, 0, 0);   // ignores compositing, so it goes first
  // Keep the relief only where there is land, then slide the sea in behind
  // it. Clipping to the real coastline is why the shading stops at the shore
  // instead of bleeding into the ocean, which the source image also covers
  // (its sea is a flat 206, a value plenty of dry land shares, so there is no
  // reading land off the image itself).
  //
  // The two outlines are the ones the SVG has just drawn, reused as a Path2D
  // and scaled from the 600-unit viewBox to the canvas. Asking d3 to project
  // the 50m coastline a second time, into a canvas context, measured 115 ms a
  // frame on a Pi-class machine -- more than the whole pixel pass -- and this
  // is the same geometry for nothing.
  const s = res / SIZE;
  cctx.save();
  cctx.scale(s, s);
  cctx.globalCompositeOperation = "destination-in";
  cctx.fill(new Path2D(shore));
  cctx.globalCompositeOperation = "destination-over";
  cctx.fillStyle = getComputedStyle(holder).getPropertyValue("--dial").trim() || "#fff";
  cctx.fill(new Path2D(rim));
  cctx.restore();
  cctx.globalCompositeOperation = "source-over";
  reliefKey = reliefKeyFor(res);
}

// A full 600x600 pass is 360,000 inverse projections, which is too much for
// every frame of a drag. Draw a coarse one now and the sharp one 140 ms after
// the last movement; the canvas is a background texture, so the soft version
// in hand is not noticeable while the globe is moving.
function scheduleRelief() {
  if (!reliefWanted()) { drawRelief(RELIEF_DRAFT); return; }
  const full = reliefFull();
  if (reliefKey === reliefKeyFor(full)) return;   // already sharp for this view
  drawRelief(RELIEF_DRAFT);
  if (reliefTimer) clearTimeout(reliefTimer);
  reliefTimer = setTimeout(() => { reliefTimer = null; drawRelief(full); }, 140);
}

function visible(lon, lat) {
  // A point is on the near side when it is within 90 degrees of the centre.
  return d3.geoDistance([lon, lat], [-rotation[0], -rotation[1]]) < Math.PI / 2;
}

function render() {
  if (!d3) return;
  projection.scale(BASE * zoom).rotate(rotation);
  gOcean.datum({ type: "Sphere" }).attr("d", path);
  gGrat.attr("d", path);
  gLand.datum(land || { type: "FeatureCollection", features: [] }).attr("d", path);
  // State lines only once the globe is zoomed in past the whole-earth view.
  // At zoom 1 the United States is about an inch across and fifty extra
  // lines inside it are noise, not information.
  gStates.attr("d", states && zoom >= 1.6 ? path(states) : null);
  gBorders.attr("d", borders ? path(borders) : null);
  // Bigger water first, smaller as you come in. One band drives both layers:
  // rank 2 is the Missouri and rank 6 a named creek, while band 0 is the
  // fifteen lakes over 10,000 km2. All 461 rivers at once on a whole-earth
  // view is a grey haze rather than a map, and all 405 lakes is a rash.
  const band = zoom < 1.3 ? 0 : zoom < 2 ? 1 : zoom < 3 ? 2 : zoom < 5 ? 3 : 4;
  const wantRivers = want.rivers();
  gRivers.attr("d", rivers && wantRivers ? path(rivers[band + 2]) : null);
  gLakes.attr("d", lakes ? path(lakes[band]) : null);
  scheduleRelief();
  if (!latest) return;

  const home = [latest.home.lon, latest.home.lat];
  const people = latest.people.filter((p) => p.lat != null && p.lon != null);
  const showArcs = want.arcs();

  gArcs.selectAll("path").data(showArcs ? people : [], (p) => p.slug)
    .join("path").attr("class", (p) => "arc" + (p.stale ? " stale" : ""))
    .attr("stroke", (p) => p.color)
    .attr("d", (p) => path({ type: "LineString", coordinates: [home, [p.lon, p.lat]] }));

  const homeXY = projection(home);
  gHome.selectAll("*").remove();
  if (visible(...home)) {
    const [x, y] = homeXY;
    gHome.append("path").attr("class", "home-mark")
      .attr("d", d3.symbol(d3.symbolStar, 150)()).attr("transform", `translate(${x},${y})`);
  }

  // Everything readable is sized in screen pixels, not viewBox units: on a
  // phone the 600-unit box is about 300 pixels wide and 12-unit text would be
  // six pixels tall.
  const px = Math.max(1, SIZE / (holder.clientWidth || SIZE));
  const row = 18 * px;

  // People who share a spot (everyone at home) become a short list beside it,
  // each marker next to its own name and a thin line back to the real place.
  const shown = people.filter((p) => visible(p.lon, p.lat))
    .map((p) => ({ p, xy: projection([p.lon, p.lat]), off: [0, 0], left: false }));
  const groups = [];
  for (const item of shown) {
    const near = groups.find((g) =>
      Math.hypot(g[0].xy[0] - item.xy[0], g[0].xy[1] - item.xy[1]) < 16 * px);
    if (near) near.push(item); else groups.push([item]);
  }
  for (const items of groups) {
    const [gx, gy] = items[0].xy;
    // Names go on the right, unless that runs off the edge or into a list.
    const left = gx > SIZE * 0.72 || (items.length === 1 && groups.some((g) =>
      g !== items && g[0].xy[0] > gx && g[0].xy[0] - gx < 80 * px &&
      Math.abs(g[0].xy[1] - gy) < (g.length + 1) / 2 * row));
    items.forEach((item, i) => {
      item.left = left;
      if (items.length === 1) return;
      const x = items[0].xy[0] + (left ? -24 : 24) * px;
      const y = items[0].xy[1] + (i - (items.length - 1) / 2) * row;
      item.off = [x - item.xy[0], y - item.xy[1]];
    });
  }

  const pins = gPins.selectAll("g.person").data(shown, (d) => d.p.slug)
    .join((enter) => {
      const g = enter.append("g").attr("class", "person");
      g.append("line").attr("class", "leader");
      g.append("circle").attr("class", "pin");
      g.append("text").attr("class", "pin-label").attr("dy", "0.35em");
      g.append("title");
      return g;
    });
  pins.attr("class", (d) => "person" + (d.p.stale ? " stale" : ""))
    .attr("transform", (d) => `translate(${d.xy[0] + d.off[0]},${d.xy[1] + d.off[1]})`);
  pins.select("line").attr("x2", (d) => -d.off[0]).attr("y2", (d) => -d.off[1])
    .attr("stroke-width", px);
  pins.select("circle").attr("fill", (d) => d.p.color).attr("r", 7 * px)
    .attr("stroke-width", 2 * px);
  pins.select("text")
    .attr("x", (d) => (d.left ? -11 : 11) * px)
    .attr("text-anchor", (d) => (d.left ? "end" : "start"))
    .style("font-size", 13 * px + "px").style("stroke-width", 3 * px + "px")
    .text((d) => d.p.name);
  pins.select("title").text((d) => describe(d.p));

  const hidden = people.length - shown.length;
  if (land !== null || !note.textContent) {
    note.textContent = hidden > 0
      ? `${hidden} ${hidden === 1 ? "person is" : "people are"} on the far side; spin the globe or tap a name.`
      : "";
  }
}

return {
  update(state) {
    latest = state;
    if (!centred) {
      rotation = [-state.home.lon, -state.home.lat, 0];
      centred = true;
    }
    render();
  },
  flyTo,
  home(toZoom) { if (latest) flyTo(latest.home.lon, latest.home.lat, toZoom); },
  zoomBy(factor) { flight = null; zoom = Math.max(0.8, Math.min(12, zoom * factor)); render(); },
  /* Degrees on screen, so a key press moves the same distance at any zoom. */
  turn(dx, dy) {
    flight = null;
    rotation = [rotation[0] + dx / zoom, Math.max(-90, Math.min(90, rotation[1] + dy / zoom)), 0];
    render();
  },
  render,
  get zoom() { return zoom; },
};
}

window.makeGlobe = makeGlobe;
