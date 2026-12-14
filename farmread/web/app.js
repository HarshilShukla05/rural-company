/* FarmRead front end. No framework, no tracking. */
(() => {
"use strict";
const $ = (id) => document.getElementById(id);
const DEMOS = [
  // Well-known farming belts, chosen as plain examples; none of them is anyone's own field we know of.
  { name: "Iowa corn belt", lat: 42.2, lon: -93.4 },
  { name: "Punjab wheat belt", lat: 30.8402, lon: 75.7330 },
  { name: "Beauce wheat, France", lat: 48.25, lon: 1.70 },
  { name: "Mato Grosso soy, Brazil", lat: -12.6, lon: -55.8 },
  { name: "Western Australia wheat", lat: -31.4, lon: 117.6 },
];
const state = { pin: null, polygon: null, running: false, last: null };
const fmtDate = (s) => new Date(s + "T00:00:00Z").toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const rs = (n) => "₹" + Math.round(n).toLocaleString("en-IN");
const rsK = (n) => "₹" + (n / 1000).toFixed(n >= 100000 ? 0 : 1).replace(/\.0$/, "") + "k";
// Sentinel-2 photographs land from 56°S to 84°N.
const onEarth = (la, lo) => Number.isFinite(la) && Number.isFinite(lo) && la >= -56 && la <= 84 && lo >= -180 && lo <= 180;
const OUTSIDE = "Sentinel-2 photographs land from 56°S to 84°N. Drop the pin inside that band.";
// History starts in autumn so the first winter crop is whole; call that "since" the next year.
const sinceYear = (meta) => { if (!meta) return "2019"; const d = new Date(meta.start + "T00:00:00Z"); return String(d.getUTCFullYear() + (d.getUTCMonth() >= 6 ? 1 : 0)); };
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function toast(msg, ms = 3800) {
  const t = $("toast"); t.textContent = msg; t.classList.add("on");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.remove("on"), ms);
}

/* ---------------- map ---------------- */
const map = L.map("map", { zoomControl: true, attributionControl: true, worldCopyJump: true }).setView([25, 10], 2);
L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {
  maxZoom: 19, maxNativeZoom: 18,
  attribution: "Imagery &copy; Esri, Maxar, Earthstar Geographics",
}).addTo(map);
L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}", {
  maxZoom: 19, maxNativeZoom: 18, opacity: 0.85,
}).addTo(map);
const pinIcon = L.divIcon({ className: "", html: '<div class="pinmark"></div>', iconSize: [22, 22], iconAnchor: [11, 11] });
let marker = null, ring = null, poly = null;

function setPin(lat, lon, { fly = true } = {}) {
  lon = ((lon + 540) % 360) - 180;   // the map wraps; keep longitudes in -180..180
  if (!onEarth(lat, lon)) { toast(OUTSIDE); return; }
  state.pin = { lat: +lat.toFixed(5), lon: +lon.toFixed(5) }; state.polygon = null;
  if (poly) { poly.remove(); poly = null; }
  if (!marker) {
    marker = L.marker([lat, lon], { icon: pinIcon, draggable: true }).addTo(map);
    marker.on("dragend", (e) => { const p = e.target.getLatLng(); setPin(p.lat, p.lng, { fly: false }); });
  } else marker.setLatLng([lat, lon]);
  const r = +$("radius").value;
  if (!ring) ring = L.circle([lat, lon], { radius: r, color: "#b6ff3b", weight: 2, fillOpacity: 0.12 }).addTo(map);
  else ring.setLatLng([lat, lon]).setRadius(r);
  if (fly) map.flyTo([lat, lon], Math.max(map.getZoom(), 16), { duration: 1.2 });
  $("maphint").hidden = true;
  $("pinbox").innerHTML = `Pin at <b>${state.pin.lat.toFixed(4)}, ${state.pin.lon.toFixed(4)}</b>. Drag it onto the middle of the field.`;
  $("scan").disabled = state.running;
}

function setPolygon(pts) {
  if (pts.some(([a, b]) => !onEarth(a, b))) { toast(OUTSIDE); return; }
  state.polygon = pts; state.pin = null;
  [marker, ring, poly].forEach((l) => l && l.remove()); marker = ring = null;
  poly = L.polygon(pts, { color: "#b6ff3b", weight: 2, fillOpacity: 0.12 }).addTo(map);
  map.flyToBounds(poly.getBounds(), { maxZoom: 17, duration: 1.2 });
  $("maphint").hidden = true;
  $("pinbox").innerHTML = `Field with <b>${pts.length} corners</b>.`;
  $("scan").disabled = state.running;
}

map.on("click", (e) => { if (!state.running) setPin(e.latlng.lat, e.latlng.lng, { fly: map.getZoom() < 14 }); });
$("radius").addEventListener("change", () => { if (ring) ring.setRadius(+$("radius").value); });

/* ---------------- inputs ---------------- */
function parseCoords(t) {
  const nums = (t.match(/-?\d+(?:\.\d+)?/g) || []).map(Number);
  const pts = [];
  for (let i = 0; i + 1 < nums.length; i += 2) pts.push([nums[i], nums[i + 1]]);
  return pts;
}
$("where").addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = $("q").value.trim();
  if (!q) return;
  // Links, and coordinates written with N/S/E/W or degrees-minutes-seconds, are read by the server.
  if (/^https?:\/\//i.test(q) || /goo\.gl|google\./i.test(q) || /[°′″'"NSEWnsew]/.test(q)) {
    const isLink = /^https?:\/\//i.test(q) || /goo\.gl|google\./i.test(q);
    try {
      const r = await fetch("/api/resolve", { method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ where: !isLink || /^https?:/i.test(q) ? q : "https://" + q }) });
      const j = await r.json();
      if (!r.ok) throw new Error(j.detail || j.message || "Could not read that link");
      if (j.corners) setPolygon(j.corners); else setPin(j.lat, j.lon);
    } catch (err) { toast(err.message); }
    return;
  }
  const pts = parseCoords(q);
  if (pts.length === 1) setPin(pts[0][0], pts[0][1]);
  else if (pts.length >= 3) setPolygon(pts);
  else toast("Paste coordinates like 41.9500, -93.4000, or a Google Maps link.");
});
$("locate").addEventListener("click", () => {
  if (!navigator.geolocation) return toast("Your browser can't share location.");
  navigator.geolocation.getCurrentPosition(
    (p) => setPin(p.coords.latitude, p.coords.longitude),
    () => toast("Location not shared. Tap the map instead."), { enableHighAccuracy: true, timeout: 10000 });
});
DEMOS.forEach((d) => {
  const b = document.createElement("button"); b.className = "ghost"; b.textContent = d.name;
  b.onclick = () => { if (!state.running) setPin(d.lat, d.lon); };
  $("demos").appendChild(b);
});

/* ---------------- live chart ---------------- */
const chart = { pts: [], clouds: [], start: null, end: null, seasons: null, kinds: null };
const BAND_COLORS = ["#58c4ff", "#ffc83d", "#c58b52", "#c58bff"];
// Season windows come from the scan itself (each field gets its own), so bands appear once it finishes.
function bands() {
  const kinds = chart.kinds || [];
  return (chart.seasons || []).map((s) => ({
    k: s.kind, label: s.season, use: s.use, c: BAND_COLORS[Math.max(0, kinds.indexOf(s.kind)) % BAND_COLORS.length],
    s: new Date(s.start + "T00:00:00Z"), e: new Date(s.end + "T00:00:00Z"),
  }));
}
function drawChart(cv, opts = {}) {
  const ctx = cv.getContext("2d");
  const W = opts.w || cv.clientWidth, H = opts.h || cv.clientHeight;
  if (!opts.w) { const d = devicePixelRatio || 1; cv.width = W * d; cv.height = H * d; ctx.setTransform(d, 0, 0, d, 0, 0); }
  const pad = opts.pad || { l: 36, r: 12, t: 14, b: 26 };
  const x0 = opts.x || 0, y0 = opts.y || 0;
  if (!opts.w) ctx.clearRect(0, 0, W, H);
  if (!chart.start) return;
  const t0 = chart.start.getTime(), t1 = chart.end.getTime();
  const X = (d) => x0 + pad.l + ((d - t0) / (t1 - t0)) * (W - pad.l - pad.r);
  const Y = (v) => y0 + pad.t + (1 - Math.max(0, Math.min(1, v))) * (H - pad.t - pad.b);
  for (const b of bands()) {
    if (b.e <= chart.start || b.s >= chart.end) continue;
    const lit = b.use.startsWith("cropped") || b.use === "green all year";
    ctx.fillStyle = b.c + (lit ? "38" : "14");
    const xa = Math.max(X(b.s), x0 + pad.l), xb = Math.min(X(b.e), x0 + W - pad.r);
    ctx.fillRect(xa, y0 + pad.t, xb - xa, H - pad.t - pad.b);
    if (!opts.noLabels && xb - xa > 34) { ctx.fillStyle = b.c + "cc"; ctx.font = "11px system-ui"; ctx.fillText(b.k, xa + 4, y0 + pad.t + 12); }
  }
  ctx.strokeStyle = "#1f3d2a"; ctx.lineWidth = 1; ctx.font = (opts.font || 11) + "px system-ui"; ctx.fillStyle = "#9bb8a4";
  for (const v of [0, 0.25, 0.5, 0.75, 1]) {
    ctx.beginPath(); ctx.moveTo(x0 + pad.l, Y(v)); ctx.lineTo(x0 + W - pad.r, Y(v)); ctx.stroke();
    if (!opts.noLabels) ctx.fillText(v.toFixed(2), x0 + 2, Y(v) + 4);
  }
  if (!opts.noLabels) {
    for (let y = chart.start.getUTCFullYear() + 1; y <= chart.end.getUTCFullYear(); y++) {
      const xx = X(Date.UTC(y, 0, 1)); ctx.fillText(String(y), xx - 14, y0 + H - 8);
    }
  }
  ctx.fillStyle = "#9bb8a466";
  for (const d of chart.clouds) ctx.fillRect(X(d) - 1, y0 + H - pad.b - 5, 2, 5);
  const pts = chart.pts.slice().sort((a, b) => a.t - b.t);
  if (opts.line !== false && pts.length > 2) {
    ctx.beginPath(); ctx.lineWidth = opts.lw || 2; ctx.strokeStyle = "#b6ff3baa";
    pts.forEach((p, i) => (i ? ctx.lineTo(X(p.t), Y(p.v)) : ctx.moveTo(X(p.t), Y(p.v))));
    ctx.stroke();
  }
  const now = performance.now();
  for (const p of pts) {
    const age = Math.min(1, (now - p.born) / 500);
    const r = (opts.dot || 3) * (1 + (1 - age) * 2);
    ctx.beginPath(); ctx.arc(X(p.t), Y(p.v), r, 0, 7);
    ctx.fillStyle = ndviColor(p.v); ctx.shadowColor = ndviColor(p.v); ctx.shadowBlur = opts.w ? 0 : 8 * (1 - age) + 2;
    ctx.fill(); ctx.shadowBlur = 0;
  }
}
function ndviColor(v) {
  const stops = [[0, [139, 90, 43]], [0.3, [197, 139, 82]], [0.5, [255, 200, 61]], [0.7, [61, 220, 132]], [0.85, [182, 255, 59]]];
  let a = stops[0], b = stops[stops.length - 1];
  for (let i = 0; i < stops.length - 1; i++) if (v >= stops[i][0] && v <= stops[i + 1][0]) { a = stops[i]; b = stops[i + 1]; }
  const f = b[0] === a[0] ? 0 : Math.max(0, Math.min(1, (v - a[0]) / (b[0] - a[0])));
  const c = a[1].map((x, i) => Math.round(x + (b[1][i] - x) * f));
  return `rgb(${c.join(",")})`;
}
let raf = 0;
function animate() { drawChart($("chart")); if (state.running) raf = requestAnimationFrame(animate); }

/* ---------------- scan ---------------- */
$("scan").addEventListener("click", () => runScan());
async function runScan() {
  if (state.running || (!state.pin && !state.polygon)) return;
  state.running = true; $("scan").disabled = true; $("scan").textContent = "Scanning…";
  $("radar").hidden = false; $("live").hidden = false; $("results").hidden = true;
  chart.pts = []; chart.clouds = []; chart.start = chart.end = chart.seasons = chart.kinds = null;
  const ctr = { pass: 0, clear: 0, cloud: 0, total: 0, best: null };
  ["cPass", "cClear", "cCloud"].forEach((k) => ($(k).textContent = "0")); $("cGreen").textContent = "–"; $("prog").style.width = "0%";
  $("ticker").textContent = "Finding the satellite's passes over your field…";
  $("live").scrollIntoView({ behavior: "smooth", block: "start" });
  animate();
  const body = { radius: +$("radius").value, soil: $("soil").value };
  if (state.polygon) body.polygon = state.polygon; else Object.assign(body, state.pin);
  const res = { field: null, meta: null, seasons: null, advice: null, cached: false };
  updateUrl(body);
  try {
    const r = await fetch("/api/analyze", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    if (!r.ok) { let m = "Scan failed. Try again in a minute."; try { const j = await r.json(); m = j.message || j.detail || m; } catch {} throw new Error(m); }
    res.cached = (r.headers.get("x-farmread-cache") || "") !== "miss";
    const reader = r.body.getReader(); const dec = new TextDecoder(); let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n")) >= 0) {
        const lineTxt = buf.slice(0, i); buf = buf.slice(i + 1);
        if (!lineTxt.trim()) continue;
        const e = JSON.parse(lineTxt);
        if (e.t === "error") throw new Error(e.message);
        handle(e, res, ctr);
        if (res.cached && e.t === "pass") await new Promise((ok) => setTimeout(ok, 6)); // replay with a little drama
      }
    }
    if (!res.seasons) throw new Error("The scan stopped early. Try again in a few minutes.");
    $("prog").style.width = "100%";
    $("ticker").textContent = `Done: ${ctr.pass} passes read${res.cached ? " (saved scan)" : ""}`;
    if (res.seasons.partial) toast("The scan ran out of time, so the oldest years may be thin. Scan again later for the full record.", 7000);
    state.last = res;
    showResults(res);
  } catch (err) {
    toast(err.message, 6000);
    $("ticker").textContent = err.message;
  } finally {
    state.running = false; cancelAnimationFrame(raf); drawChart($("chart"));
    $("radar").hidden = true; $("scan").disabled = false; $("scan").textContent = "Scan again";
  }
}
function handle(e, res, ctr) {
  if (e.t === "field") res.field = e;
  else if (e.t === "meta") {
    res.meta = e; ctr.total = e.passes;
    chart.start = new Date(e.start + "T00:00:00Z"); chart.end = new Date(e.end + "T00:00:00Z");
    $("ticker").textContent = `${e.passes} passes to read, from ${fmtDate(e.start)}`;
  } else if (e.t === "pass") {
    ctr.pass++; $("cPass").textContent = ctr.pass;
    const t = Date.parse(e.date + "T00:00:00Z");
    if (e.status === "ok") {
      ctr.clear++; $("cClear").textContent = ctr.clear;
      chart.pts.push({ t, v: e.ndvi, born: performance.now() });
      if (!ctr.best || e.ndvi > ctr.best.ndvi) { ctr.best = e; $("cGreen").textContent = e.ndvi.toFixed(2); }
      $("ticker").textContent = `${fmtDate(e.date)} · greenness ${e.ndvi.toFixed(2)}`;
    } else if (e.status === "cloudy") {
      ctr.cloud++; $("cCloud").textContent = ctr.cloud; chart.clouds.push(t);
      $("ticker").textContent = `${fmtDate(e.date)} · cloudy, skipped`;
    }
    if (ctr.total) $("prog").style.width = Math.min(98, (100 * ctr.pass) / ctr.total) + "%";
  } else if (e.t === "seasons") { res.seasons = e; chart.seasons = e.seasons; chart.kinds = e.kinds; }
  else if (e.t === "advice") res.advice = e;
}
function updateUrl(b) {
  const u = new URL(location.href);
  u.search = "";
  if (b.polygon) u.searchParams.set("field", b.polygon.map((p) => p.map((v) => v.toFixed(5)).join(",")).join(";"));
  else u.searchParams.set("pin", `${b.lat.toFixed(4)},${b.lon.toFixed(4)}`);
  if (b.radius !== 35) u.searchParams.set("r", b.radius);
  if (b.soil !== "loam") u.searchParams.set("soil", b.soil);
  history.replaceState(null, "", u);
}

/* ---------------- results ---------------- */
function showResults(res) {
  const { seasons, clues, stats } = res.seasons;
  const kinds = res.seasons.kinds || [];
  const since = sinceYear(res.meta);
  const india = res.seasons.scheme === "india";
  const adv = res.advice;
  $("results").hidden = false;
  const done = seasons.filter((s) => s.use !== "season under way" && s.clear > 0);
  const farmed = done.filter((s) => s.use.startsWith("cropped")).length;
  const greenYears = done.filter((s) => s.use === "green all year").length;
  $("headline").textContent = !stats.clear_passes
    ? "Clouds hid this field on almost every pass. Try a pin nearby."
    : !farmed && stats.greenest_ndvi < 0.3
    ? `This spot never turned green since ${since}. It may be a building, a road, desert or bare land, not a farm.`
    : greenYears && greenYears >= done.length / 2
    ? `This spot stayed green all year in ${greenYears} of ${done.length} years: pasture, orchard, a perennial crop or trees.`
    : `This field was farmed in ${farmed} of ${done.length} seasons since ${since}, and green on ${Math.round(100 * stats.green_days_share)}% of clear days.`;
  $("stats").innerHTML = [
    [stats.clear_passes ?? 0, "clear looks from space"],
    [stats.greenest_date ? fmtDate(stats.greenest_date) : "–", `greenest day${stats.greenest_ndvi ? ` (${stats.greenest_ndvi.toFixed(2)})` : ""}`],
    [`${farmed}/${done.length}`, "seasons with a crop"],
    [res.field ? `${res.field.acres} acres` : "–", "area scanned"],
  ].map(([b, s]) => `<div class="stat"><b>${esc(b)}</b><span>${esc(s)}</span></div>`).join("");

  // season grid, one row per crop year, one column per season this field has
  const years = {};
  for (const s of seasons) (years[s.row] = years[s.row] || {})[s.kind] = s;
  let delay = 0;
  $("seasons").innerHTML = Object.keys(years).sort().map((y) => {
    const row = kinds.map((k) => {
      const s = years[y][k]; delay += 60;
      if (!s) return `<div class="tile na"><small>${esc(k)}</small><b>no pictures</b></div>`;
      const green = s.use.startsWith("cropped") || s.use === "green all year";
      const cls = green ? "" : s.clear ? "fallow" : "na";
      const bg = cls ? "" : `background:linear-gradient(135deg, ${ndviColor(s.peak)}, ${ndviColor(Math.max(0, s.peak - 0.25))})`;
      const label = !s.clear ? "too cloudy to tell" : s.peak < 0 ? "under water" : s.use;
      return `<div class="tile ${cls}" style="${bg};animation-delay:${delay}ms"><small>${esc(k)}</small><b>${esc(label)}</b>${s.clear ? `<small>peak ${s.peak.toFixed(2)} · ${s.clear} look${s.clear === 1 ? "" : "s"}</small>` : ""}</div>`;
    }).join("");
    return `<div class="syear" style="grid-template-columns:5.5em repeat(${kinds.length}, 1fr)"><div class="y">${esc(y)}</div>${row}</div>`;
  }).join("");
  $("seasonNote").textContent = india ? "Seasons use India's calendar: kharif, rabi and zaid."
    : res.seasons.scheme === "derived" ? `Seasons come from this field's own green-ups since ${since}: ${kinds.join(", ")}.`
    : "No crop cycle repeats here, so each row is one calendar year.";
  $("clues").innerHTML = Object.entries(clues).map(([k, v]) => `<li><b>${esc(k)}:</b> ${esc(v)}</li>`).join("");

  // what to grow (India only for now)
  $("advice").hidden = !adv.available;
  $("adviceOff").hidden = !!adv.available;
  $("adviceOff").textContent = adv.message || "";
  $("wrappedTitle").textContent = india ? "Your Khet Wrapped" : "Your field, wrapped";
  if (!adv.available) {
    drawCard(res, farmed, done.length);
    setupShare(res, farmed, done.length);
    setTimeout(() => $("results").scrollIntoView({ behavior: "smooth", block: "start" }), 300);
    return;
  }
  const c = adv.climate;
  let line = `Rain here averages about ${Math.round(c.rain_mm)} mm a year (${Math.round(c.rain_min)} to ${Math.round(c.rain_max)}), with about ${Math.round(c.hot40_days)} days over 40°C.`;
  if (c.rain_mm < 450) line += " This is dry country: every crop below needs dependable irrigation.";
  if (res.field && res.field.lat < 21) line += " Crop scores are tuned for the north Indian plains, so read them as rough here.";
  $("climateLine").textContent = line;
  let rots = (adv.rotations || []).slice(0, 3);
  if (!rots.length) {  // no full-year plan fits; show the best single crops instead
    rots = adv.crops.filter((c) => c.score >= 60).sort((a, b) => b.expected_net_rs_acre - a.expected_net_rs_acre).slice(0, 3)
      .map((c) => ({ rotation: `${c.crop} (${c.season})`, expected_net_rs_acre: c.expected_net_rs_acre,
        net_rs_acre_if_all_goes_well: c.net_rs_acre, irrigation_mm: c.irrigation_mm, market_risk: c.market_risk, per: "/acre a season" }));
  }
  $("rotations").innerHTML = rots.length ? rots.map((r, i) => `
    <div class="rot ${i ? "" : "top"}"><span class="rank">#${i + 1}</span>
      <h4>${esc(r.rotation)}</h4>
      <div class="money">${rs(r.expected_net_rs_acre)}<small class="muted"> ${r.per || "/acre/yr"}</small></div>
      <p>Up to ${rs(r.net_rs_acre_if_all_goes_well)} in a good year · about ${Math.round(r.irrigation_mm)} mm of irrigation · market risk ${esc(r.market_risk)}</p>
    </div>`).join("") : `<p class="muted">No crop plan scores well enough here. The climate looks hard for the crops in our list.</p>`;
  const rows = adv.crops.slice().sort((a, b) => b.expected_net_rs_acre - a.expected_net_rs_acre);
  $("crops").innerHTML = `<table><tr><th>Crop</th><th>Season</th><th>Fit</th><th>Expected ₹/acre</th><th>Irrigations</th><th>Note</th></tr>${rows.map((r) => `
    <tr><td>${esc(r.crop)}</td><td>${esc(r.season)}</td><td><span class="meter"><i style="width:${r.score}%"></i></span> ${r.score}</td>
    <td>${rs(r.expected_net_rs_acre)}</td><td>${r.irrigations}</td><td class="muted">${esc(r.note || "")}</td></tr>`).join("")}</table>`;

  drawCard(res, farmed, done.length);
  setupShare(res, farmed, done.length);
  setTimeout(() => $("results").scrollIntoView({ behavior: "smooth", block: "start" }), 300);
}

/* ---------------- Khet Wrapped card ---------------- */
function drawCard(res, farmed, seen) {
  const cv = $("card"), ctx = cv.getContext("2d"), W = 1080, H = 1350;
  const g = ctx.createLinearGradient(0, 0, W, H); g.addColorStop(0, "#0b2414"); g.addColorStop(0.6, "#07120c"); g.addColorStop(1, "#1a1405");
  ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);
  for (let i = 0; i < 26; i++) { ctx.beginPath(); ctx.arc((i * 397) % W, (i * 613) % H, 2 + (i % 5), 0, 7); ctx.fillStyle = "#b6ff3b18"; ctx.fill(); }
  const st = res.seasons.stats;
  const india = res.seasons.scheme === "india";
  ctx.fillStyle = "#b6ff3b"; ctx.font = "800 34px system-ui"; ctx.fillText(india ? "MY KHET WRAPPED" : "MY FIELD, WRAPPED", 80, 120);
  ctx.fillStyle = "#9bb8a4"; ctx.font = "500 30px system-ui";
  ctx.fillText(`${fmtDate(res.meta.start)} to ${fmtDate(res.meta.end)}, read from space`, 80, 170);
  ctx.fillStyle = "#e9f5ec"; ctx.font = "800 92px system-ui";
  ctx.fillText(`Green on ${Math.round(100 * (st.green_days_share || 0))}%`, 80, 300);
  ctx.font = "700 56px system-ui"; ctx.fillText("of clear days", 80, 370);
  // chart
  ctx.fillStyle = "#0d1f15"; roundRect(ctx, 60, 420, W - 120, 380, 28); ctx.fill();
  drawChart(cv, { w: W - 160, h: 340, x: 80, y: 440, pad: { l: 10, r: 10, t: 10, b: 20 }, noLabels: true, dot: 6, lw: 4 });
  // stats
  const boxes = [[String(st.clear_passes || 0), "satellite looks"], [`${farmed}/${seen}`, "seasons farmed"], [st.greenest_date ? fmtDate(st.greenest_date).replace(/ \d{4}$/, "") : "–", "greenest day"]];
  boxes.forEach(([b, s], i) => {
    const x = 60 + i * 330; ctx.fillStyle = "#10261a"; roundRect(ctx, x, 840, 300, 170, 24); ctx.fill();
    ctx.fillStyle = "#b6ff3b"; ctx.font = "800 58px system-ui"; ctx.fillText(b, x + 28, 925);
    ctx.fillStyle = "#9bb8a4"; ctx.font = "500 28px system-ui"; ctx.fillText(s, x + 28, 975);
  });
  if (res.advice.available) {
    const top = (res.advice.rotations || [])[0];
    ctx.fillStyle = "#9bb8a4"; ctx.font = "600 30px system-ui"; ctx.fillText("Best plan for this land, on paper", 80, 1085);
    ctx.fillStyle = "#e9f5ec"; ctx.font = "800 44px system-ui";
    wrapText(ctx, top ? cap(top.rotation) : "Needs a closer look", 80, 1140, W - 160, 52);
    if (top) { ctx.fillStyle = "#ffc83d"; ctx.font = "800 44px system-ui"; ctx.fillText(`about ${rsK(top.expected_net_rs_acre)} per acre a year`, 80, 1250); }
  } else {
    const kinds = (res.seasons.kinds || []).filter((k) => k !== "Year");
    ctx.fillStyle = "#9bb8a4"; ctx.font = "600 30px system-ui";
    ctx.fillText(kinds.length ? "This field's growing seasons" : "Growing pattern", 80, 1085);
    ctx.fillStyle = "#e9f5ec"; ctx.font = "800 44px system-ui";
    const clue = Object.values(res.seasons.clues || {})[0] || "";
    wrapText(ctx, kinds.length ? kinds.join("  ·  ") : cap(clue.split(":")[0] || "Read from space"), 80, 1140, W - 160, 52);
    ctx.fillStyle = "#ffc83d"; ctx.font = "800 40px system-ui";
    ctx.fillText(`${res.field ? res.field.lat.toFixed(2) + ", " + res.field.lon.toFixed(2) : ""}`, 80, 1250);
  }
  ctx.fillStyle = "#b6ff3b"; ctx.font = "800 34px system-ui"; ctx.fillText("Scan yours free → farmread.discomp.cloud", 80, 1310);
}
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
function roundRect(c, x, y, w, h, r) { c.beginPath(); c.moveTo(x + r, y); c.arcTo(x + w, y, x + w, y + h, r); c.arcTo(x + w, y + h, x, y + h, r); c.arcTo(x, y + h, x, y, r); c.arcTo(x, y, x + w, y, r); c.closePath(); }
function wrapText(c, t, x, y, w, lh) {
  let line = "";
  for (const word of t.split(" ")) {
    const test = line ? line + " " + word : word;
    if (c.measureText(test).width > w && line) { c.fillText(line, x, y); line = word; y += lh; } else line = test;
  }
  c.fillText(line, x, y);
}
function setupShare(res, farmed, seen) {
  const url = location.href;
  const st = res.seasons.stats;
  const what = res.seasons.scheme === "india" ? "My khet" : "This field";
  const text = `${what}, read from space: green on ${Math.round(100 * (st.green_days_share || 0))}% of clear days, farmed ${farmed} of ${seen} seasons since ${sinceYear(res.meta)}. Scan any field on Earth free:`;
  $("shareX").href = "https://x.com/intent/post?text=" + encodeURIComponent(text) + "&url=" + encodeURIComponent(url);
  $("shareWa").href = "https://wa.me/?text=" + encodeURIComponent(text + " " + url);
  $("copy").onclick = async () => { try { await navigator.clipboard.writeText(url); toast("Link copied"); } catch { toast(url, 8000); } };
  $("dl").onclick = () => $("card").toBlob((b) => { const a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = "field-wrapped.png"; a.click(); });
  if (navigator.canShare) {
    $("shareNative").hidden = false;
    $("shareNative").onclick = () => $("card").toBlob(async (b) => {
      const file = new File([b], "field-wrapped.png", { type: "image/png" });
      const data = navigator.canShare({ files: [file] }) ? { files: [file], text, url } : { text, url };
      try { await navigator.share(data); } catch {}
    });
  }
}

/* ---------------- shared links ---------------- */
(function boot() {
  const p = new URLSearchParams(location.search);
  if (p.get("r") && [...$("radius").options].some((o) => o.value === p.get("r"))) $("radius").value = p.get("r");
  if (p.get("soil") && [...$("soil").options].some((o) => o.value === p.get("soil"))) $("soil").value = p.get("soil");
  if (p.get("pin")) {
    const pts = parseCoords(p.get("pin"));
    if (pts.length === 1 && onEarth(...pts[0])) { setPin(pts[0][0], pts[0][1]); setTimeout(runScan, 900); }
  } else if (p.get("field")) {
    const pts = p.get("field").split(";").map((s) => s.split(",").map(Number)).filter((a) => a.length === 2 && a.every(Number.isFinite));
    if (pts.length >= 3 && pts.length <= 40) { setPolygon(pts); setTimeout(runScan, 900); }
  }
})();
})();
