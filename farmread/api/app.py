"""FarmRead API (Cloud Run). Streams a field's satellite crop history as NDJSON.

Abuse limits here are the second line; the Cloudflare Worker in front is the
first (per-IP rate limits, daily caps, edge cache). This service also:
  * refuses requests without the shared origin key (so the Worker can't be skipped)
  * accepts points anywhere Sentinel-2 photographs land (56°S to 84°N), fields up to 25 ha,
    pins with radius 15-150 m; crop plans and earnings only for India
  * runs at most KP_MAX_CONCURRENT scans per instance, KP_DAILY_CAP fresh scans a day
  * caches finished scans, and stops any scan at KP_DEADLINE_S seconds
"""
import collections, hashlib, json, math, os, re, threading, time, urllib.parse, urllib.request, datetime as dt
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import StreamingResponse, JSONResponse
import engine
import seasons as S
from location import is_maps_host

ORIGIN_KEY = os.environ.get("KP_ORIGIN_KEY", "")
MAX_CONC = int(os.environ.get("KP_MAX_CONCURRENT", "2"))
DAILY_CAP = int(os.environ.get("KP_DAILY_CAP", "100"))
DEADLINE = int(os.environ.get("KP_DEADLINE_S", "150"))
MAX_HA = 25.0

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_sem = threading.BoundedSemaphore(MAX_CONC)
_day = {"d": None, "n": 0}
_daylock = threading.Lock()
_cache = collections.OrderedDict()   # key -> (expires, [events])
_clock = threading.Lock()
CACHE_TTL, CACHE_MAX = 3 * 86400, 800
NUM = r"-?\d+(?:\.\d+)?"


def check_key(req: Request):
    if ORIGIN_KEY and req.headers.get("x-origin-key") != ORIGIN_KEY:
        raise HTTPException(403, "forbidden")


def check_point(lat, lon):
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(400, "That isn't a place on Earth. Try: 41.95, -93.40")
    if not -56 <= lat <= 84:
        raise HTTPException(400, "Sentinel-2 doesn't photograph land this far north or south.")


class _Landed(Exception):
    def __init__(self, url):
        self.url = url


def resolve_text(where: str):
    """Free text -> list of (lat, lon). Never touches the file system; only Google Maps links are fetched."""
    import location as L
    w = where.strip()[:400]
    if w.startswith("http"):
        host = urllib.parse.urlparse(w).hostname or ""
        if not is_maps_host(host):
            raise HTTPException(400, "Only Google Maps links are supported")
        if host in ("maps.app.goo.gl", "goo.gl"):
            class NoOff(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, req, fp, code, msg, hdrs, newurl):
                    h = urllib.parse.urlparse(newurl).hostname or ""
                    if not (is_maps_host(h) or h.startswith("consent.google.")):
                        raise HTTPException(400, "That link does not lead to Google Maps")
                    if h.startswith("consent.google."):      # don't load the consent page; the link is inside it
                        raise _Landed(newurl)
                    return super().redirect_request(req, fp, code, msg, hdrs, newurl)
            op = urllib.request.build_opener(NoOff)
            try:
                with op.open(urllib.request.Request(w, headers={"User-Agent": "farmread/1.0"}), timeout=8) as r:
                    w = r.geturl()
            except _Landed as e:
                w = e.url
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(400, "Couldn't open that short link. Paste the long Maps link or the coordinates.")
        try:
            return L.from_maps_url(w)
        except Exception:
            raise HTTPException(400, "No coordinates found in that Maps link")
    pts = L.parse_points(w)
    if not pts:
        raise HTTPException(400, "Could not read a location. Try: 41.9500, -93.4000")
    return pts


def field_from(body: dict):
    """Returns (geom, key, centre_lat, centre_lon, desc)."""
    from location import pin_circle
    from shapely.geometry import Polygon
    r = float(body.get("radius") or 35)
    if not 15 <= r <= 150:
        raise HTTPException(400, "radius must be 15 to 150 m")
    if body.get("polygon"):
        pts = body["polygon"]
        if not isinstance(pts, list) or not 3 <= len(pts) <= 40:
            raise HTTPException(400, "polygon needs 3 to 40 corners")
        pts = [(float(a), float(b)) for a, b in pts]
    elif body.get("lat") is not None:
        pts = [(float(body["lat"]), float(body["lon"]))]
    elif body.get("where"):
        pts = resolve_text(str(body["where"]))
    else:
        raise HTTPException(400, "give lat/lon, polygon or where")
    for la, lo in pts:
        check_point(la, lo)
    if len(pts) == 1:
        la, lo = round(pts[0][0], 5), round(pts[0][1], 5)
        g = pin_circle(la, lo, r)
        key = f"pin:{la:.4f},{lo:.4f},{int(r)}"
        desc = f"{r:.0f} m around the pin"
    elif len(pts) == 2:
        raise HTTPException(400, "two points is not a field: give one pin or 3+ corners")
    else:
        g = Polygon([(lo, la) for la, lo in pts])
        if not g.is_valid:
            g = g.convex_hull
        key = "poly:" + hashlib.sha1(json.dumps([[round(a, 5), round(b, 5)] for a, b in pts]).encode()).hexdigest()[:16]
        desc = f"field of {len(pts)} corners"
    ha = engine.fs.field_area_m2(g) / 1e4
    if ha > MAX_HA:
        raise HTTPException(400, f"field is {ha:.0f} ha; the limit is {MAX_HA:.0f} ha")
    c = g.centroid
    return g, key, c.y, c.x, dict(desc=desc, area_ha=round(ha, 2), acres=round(ha * 2.4711, 2))


def cache_get(key):
    with _clock:
        v = _cache.get(key)
        if v and v[0] > time.time():
            _cache.move_to_end(key)
            return v[1]
        _cache.pop(key, None)


def cache_put(key, events):
    with _clock:
        _cache[key] = (time.time() + CACHE_TTL, events)
        while len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)


def take_daily():
    with _daylock:
        d = dt.date.today().isoformat()
        if _day["d"] != d:
            _day.update(d=d, n=0)
        if _day["n"] >= DAILY_CAP:
            return False
        _day["n"] += 1
        return True


def line(o):
    return (json.dumps(o, separators=(",", ":")) + "\n").encode()


@app.get("/health")  # not /healthz: Cloud Run reserves paths ending in z
def health():
    return {"ok": True, "today": _day, "cached": len(_cache)}


@app.post("/resolve")
async def resolve(req: Request):
    check_key(req)
    body = await req.json()
    pts = resolve_text(str(body.get("where", "")))
    la, lo = pts[0] if len(pts) < 3 else (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    check_point(la, lo)
    return {"lat": round(la, 6), "lon": round(lo, 6), "corners": pts if len(pts) >= 3 else None}


@app.get("/rank")
def rank(req: Request, lat: float, lon: float, soil: str = "loam", ph: float | None = None):
    check_key(req)
    if not engine.in_india(lat, lon):
        raise HTTPException(400, "Crop plans cover India only for now")
    if soil not in engine.SOILS or (ph is not None and not 4 <= ph <= 10):
        raise HTTPException(400, "bad soil or pH")
    return engine.rank(lat, lon, soil, ph)


@app.post("/analyze")
async def analyze(req: Request):
    check_key(req)
    raw = await req.body()
    if len(raw) > 4000:
        raise HTTPException(413, "too big")
    body = json.loads(raw or b"{}")
    geom, key, lat, lon, info = field_from(body)
    soil = body.get("soil", "loam")
    soil = soil if soil in engine.SOILS else "loam"
    hit = cache_get(key)
    if hit:
        def replay():
            yield line({"t": "cached"})
            for e in hit:
                yield line(e)
        return StreamingResponse(replay(), media_type="application/x-ndjson", headers={"x-farmread-cache": "hit"})
    if not _sem.acquire(blocking=False):
        return JSONResponse({"error": "busy", "message": "Lots of farms being scanned right now. Try again in a minute."}, 503)
    if not take_daily():
        _sem.release()
        return JSONResponse({"error": "daily_cap", "message": "Today's free scans are used up. Come back tomorrow."}, 429)

    def run():
        events = []
        def emit(o):
            events.append(o)
            return line(o)
        ok = False
        try:
            yield emit({"t": "field", "lat": round(lat, 5), "lon": round(lon, 5), **info})
            deadline = time.time() + DEADLINE
            rows = []
            last = time.time()
            partial = False
            for kind, v in engine.stream_passes(geom, deadline):
                if kind == "meta":
                    yield emit({"t": "meta", **v})
                elif kind == "partial":
                    partial = True
                else:
                    rows.append(v)
                    yield emit({"t": "pass", **{k: v.get(k) for k in ("date", "status", "ndvi", "cloud") if v.get(k) is not None}})
                last = time.time()
            errs = sum(r.get("status") == "error" for r in rows)
            if not rows or errs > 0.3 * len(rows):
                yield line({"t": "error", "message": "The satellite archive isn't answering right now. Try again in a few minutes.",
                            "detail": f"read_errors {errs}/{len(rows)}"})
                return
            wet = [r["water"] for r in rows if r.get("status") == "ok" and "water" in r]
            if len(wet) >= 5 and sorted(wet)[len(wet) // 2] > 0.6:
                raise engine.NotFarmland("water")
            india = engine.in_india(lat, lon)
            res = S.read(rows, lat, india)
            clues = S.clues_india(res["seasons"]) if india else S.clues_global(res, lat)
            yield emit({"t": "seasons", "scheme": res["scheme"], "kinds": res["kinds"], "seasons": res["seasons"],
                        "cycles": res["cycles"], "clues": clues, "stats": engine.pulse_stats(rows, res["seasons"]),
                        "partial": partial})
            if india:
                yield emit({"t": "advice", "available": True, **engine.rank(lat, lon, soil)})
            else:
                yield emit({"t": "advice", "available": False,
                            "message": "Crop plans and earnings are tuned for India for now. The season history above works everywhere."})
            yield emit({"t": "done"})
            ok = sum(r.get("status") == "ok" for r in rows) >= 5 and not partial
        except engine.NotFarmland as e:
            msg = ("That pin is on water. Drop it on a field." if str(e) == "water"
                   else "No satellite pictures of land here. Drop the pin on a field.")
            yield line({"t": "error", "message": msg, "detail": "not_farmland"})
        except Exception as e:
            yield line({"t": "error", "message": "The scan stopped early. Try again in a few minutes.", "detail": type(e).__name__})
        finally:
            _sem.release()
            if ok:
                cache_put(key, events)
    return StreamingResponse(run(), media_type="application/x-ndjson", headers={"x-farmread-cache": "miss"})
