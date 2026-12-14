// FarmRead gateway. Order of defences for a scan:
//   1. body size + shape checks          (cheap, here)
//   2. edge cache of finished scans      (repeat pins cost nothing)
//   3. per-IP burst limit                (Workers Rate Limiting binding)
//   4. per-IP and site-wide daily caps   (Durable Object)
//   5. origin key, area cap, concurrency cap, deadline (Cloud Run)
import { DurableObject } from "cloudflare:workers";

const CACHE_HOST = "https://farmread-cache.internal";
const SCAN_TTL = 3 * 86400;
const CACHE_VER = "v2";   // bump when the scan's output changes, so old cached scans aren't replayed
const SOILS = new Set(["sandy", "loam", "clay_loam", "clay"]);
// Anywhere Sentinel-2 photographs land: 56°S to 84°N, every longitude.
const onEarth = (lat, lon) => lat >= -56 && lat <= 84 && lon >= -180 && lon <= 180;

const json = (obj, status = 200, extra = {}) =>
  new Response(JSON.stringify(obj), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store", ...extra },
  });

const clientIp = (req) => req.headers.get("cf-connecting-ip") || "0.0.0.0";

async function sha(s) {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(d)].slice(0, 12).map((b) => b.toString(16).padStart(2, "0")).join("");
}

function origin(env, path, init = {}) {
  const headers = new Headers(init.headers || {});
  headers.set("x-origin-key", env.ORIGIN_KEY);
  return fetch(env.ORIGIN_URL.replace(/\/$/, "") + path, { ...init, headers });
}

// Normalises a scan request so the same field always maps to the same cache key.
function normalise(body) {
  const out = {};
  const r = Number(body.radius ?? 35);
  if (!Number.isFinite(r) || r < 15 || r > 150) return null;
  out.radius = Math.round(r);
  out.soil = SOILS.has(body.soil) ? body.soil : "loam";
  if (Array.isArray(body.polygon)) {
    if (body.polygon.length < 3 || body.polygon.length > 40) return null;
    out.polygon = body.polygon.map((p) => [Number(p[0]), Number(p[1])].map((v) => Math.round(v * 1e5) / 1e5));
    if (out.polygon.flat().some((v) => !Number.isFinite(v))) return null;
    if (!out.polygon.every(([a, b]) => onEarth(a, b))) return "outside";
  } else if (body.lat != null && body.lon != null) {
    const lat = Number(body.lat), lon = Number(body.lon);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
    out.lat = Math.round(lat * 1e4) / 1e4;
    out.lon = Math.round(lon * 1e4) / 1e4;
    if (!onEarth(out.lat, out.lon)) return "outside";
  } else return null;
  return out;
}

async function scanKey(n) {
  return `${CACHE_HOST}/scan/${CACHE_VER}/${await sha(JSON.stringify(n))}`;
}

async function handleAnalyze(req, env, ctx) {
  if (req.method !== "POST") return json({ error: "method" }, 405);
  const raw = await req.text();
  if (raw.length > 4000) return json({ error: "too_big" }, 413);
  let body;
  try { body = JSON.parse(raw); } catch { return json({ error: "bad_json" }, 400); }
  const n = normalise(body);
  if (!n) return json({ error: "bad_request", message: "Drop a pin on the map first." }, 400);
  if (n === "outside") return json({ error: "outside", message: "Sentinel-2 photographs land from 56°S to 84°N. Drop the pin inside that band." }, 400);

  const cache = caches.default;
  const key = await scanKey(n);
  const hit = await cache.match(key);
  if (hit) {
    const h = new Headers(hit.headers);
    h.set("x-farmread-cache", "edge");
    return new Response(hit.body, { status: 200, headers: h });
  }

  const ip = clientIp(req);
  const burst = await env.SCAN_LIMIT.limit({ key: ip });
  if (!burst.success)
    return json({ error: "slow_down", message: "Easy there. Three scans a minute per person. Try again shortly." }, 429, { "retry-after": "60" });

  const quota = env.QUOTA.get(env.QUOTA.idFromName("global"));
  const q = await quota.take(await sha(ip), Number(env.DAILY_PER_IP), Number(env.DAILY_GLOBAL));
  if (!q.ok)
    return json({ error: q.why, message: q.why === "ip_daily"
      ? "You have used today's free scans. Come back tomorrow, or share your result card!"
      : "Today's free scans for everyone are used up. Come back tomorrow." }, 429);

  const up = await origin(env, "/analyze", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(n),
  });
  if (!up.ok || !up.body) {
    let msg = "The scanner is busy. Try again in a minute.";
    try { const j = await up.json(); msg = j.message || j.detail || msg; } catch {}
    return json({ error: "origin", message: msg }, up.status === 400 ? 400 : 503);
  }

  // Stream to the browser and keep a copy; cache it only if the scan finished.
  // (A pass-through stream, not tee(): tee() held the browser's copy back until the end.)
  const chunks = [];
  const pass = new TransformStream({ transform(chunk, ctl) { chunks.push(chunk); ctl.enqueue(chunk); } });
  ctx.waitUntil(up.body.pipeTo(pass.writable).then(async () => {
    const text = new TextDecoder().decode(await new Blob(chunks).arrayBuffer());
    if (text.includes('"t":"done"') && !text.includes('"t":"error"') && !text.includes('"partial":true')) {
      await cache.put(key, new Response(text, {
        headers: { "content-type": "application/x-ndjson", "cache-control": `public, max-age=${SCAN_TTL}` },
      }));
    }
  }).catch(() => {}));
  return new Response(pass.readable, {
    headers: { "content-type": "application/x-ndjson", "cache-control": "no-store", "x-farmread-cache": "miss" },
  });
}

async function handleRank(req, env) {
  const u = new URL(req.url);
  const lat = Math.round(Number(u.searchParams.get("lat")) * 100) / 100;
  const lon = Math.round(Number(u.searchParams.get("lon")) * 100) / 100;
  const soil = SOILS.has(u.searchParams.get("soil")) ? u.searchParams.get("soil") : "loam";
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return json({ error: "bad_request" }, 400);
  const qs = new URLSearchParams({ lat, lon, soil });
  const ph = Number(u.searchParams.get("ph"));
  if (u.searchParams.get("ph") && ph >= 4 && ph <= 10) qs.set("ph", ph.toFixed(1));
  const key = `${CACHE_HOST}/rank?${qs}`;
  const hit = await caches.default.match(key);
  if (hit) return hit;
  const up = await origin(env, `/rank?${qs}`);
  const res = new Response(up.body, {
    status: up.status,
    headers: { "content-type": "application/json", "cache-control": up.ok ? "public, max-age=86400" : "no-store" },
  });
  if (up.ok) await caches.default.put(key, res.clone());
  return res;
}

async function handleResolve(req, env) {
  if (req.method !== "POST") return json({ error: "method" }, 405);
  const raw = await req.text();
  if (raw.length > 1000) return json({ error: "too_big" }, 413);
  const up = await origin(env, "/resolve", { method: "POST", headers: { "content-type": "application/json" }, body: raw });
  return new Response(up.body, { status: up.status, headers: { "content-type": "application/json", "cache-control": "no-store" } });
}

export default {
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
    if (!url.pathname.startsWith("/api/")) return env.ASSETS.fetch(req);
    if (!env.ORIGIN_URL || !env.ORIGIN_KEY) return json({ error: "not_configured" }, 503);
    if (url.pathname !== "/api/analyze") {
      const r = await env.API_LIMIT.limit({ key: clientIp(req) });
      if (!r.success) return json({ error: "slow_down", message: "Too many requests. Try again in a minute." }, 429);
    }
    try {
      switch (url.pathname) {
        case "/api/analyze": return await handleAnalyze(req, env, ctx);
        case "/api/rank": return await handleRank(req, env);
        case "/api/resolve": return await handleResolve(req, env);
        case "/api/health": return json({ ok: true });
        default: return json({ error: "not_found" }, 404);
      }
    } catch (e) {
      return json({ error: "gateway", message: "Something went wrong. Try again." }, 502);
    }
  },
};

// One instance ("global") counts today's scans per hashed IP and for the whole site.
export class Quota extends DurableObject {
  async take(ipHash, perIp, global) {
    const day = new Date().toISOString().slice(0, 10);
    const s = this.ctx.storage;
    if ((await s.get("day")) !== day) {
      await s.deleteAll();
      await s.put("day", day);
    }
    const g = (await s.get("g")) || 0;
    if (g >= global) return { ok: false, why: "global_daily" };
    const k = "ip:" + ipHash;
    const n = (await s.get(k)) || 0;
    if (n >= perIp) return { ok: false, why: "ip_daily" };
    await s.put({ g: g + 1, [k]: n + 1 });
    return { ok: true, left: perIp - n - 1 };
  }
}
