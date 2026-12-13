"""KhetPulse engine: field crop history + what-to-grow, built for a public API.

Same science as fieldsat.py / suitability.py, tuned for speed:
  * one bucket listing per scene (not two), cached per tile and per scene
  * reads the 20 m SCL, then 20 m red + NIR for clear passes (~0.6 MB a pass)
  * last ~3 crop years, many passes in parallel
  * crop climate comes from a prebuilt India grid (build_climate_grid.py),
    so ranking a pin is an array lookup, not 20 GB of ERA5 reads
"""
import concurrent.futures as cf, datetime as dt, json, os, re, sys, threading, time, urllib.parse, urllib.request
import numpy as np

# GDAL reads JP2 headers in small pieces; bigger HTTP chunks mean far fewer round trips.
os.environ.setdefault("CPL_VSIL_CURL_CHUNK_SIZE", "524288")
os.environ.setdefault("GDAL_HTTP_VERSION", "2")
os.environ.setdefault("GDAL_HTTP_MULTIPLEX", "YES")
os.environ.setdefault("GDAL_HTTP_TIMEOUT", "20")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import fieldsat as fs          # noqa: E402  (window maths, reflectance, scene names)

INDIA = (6.0, 37.5, 68.0, 97.5)          # lat0, lat1, lon0, lon1
YEARS_BACK = int(os.environ.get("KP_YEARS_BACK", "3"))
WORKERS = int(os.environ.get("KP_WORKERS", "48"))
MIN_CLEAR = 0.8

_lock = threading.Lock()
_tile_cache = {}      # tile -> (expires, scenes)
_scene_cache = {}     # scene prefix -> band paths


def _gcs(q):
    for attempt in range(4):
        try:
            with urllib.request.urlopen(fs.API + "?" + urllib.parse.urlencode(q), timeout=20) as r:
                return json.load(r)
        except Exception:
            if attempt == 3:
                raise
            time.sleep(0.5 * 2 ** attempt)


def tile_scenes(tile):
    now = time.time()
    with _lock:
        hit = _tile_cache.get(tile)
        if hit and hit[0] > now:
            return hit[1]
    sc = fs.list_scenes(tile, dt.date(2015, 1, 1), dt.date.today())
    with _lock:
        _tile_cache[tile] = (now + 6 * 3600, sc)
    return sc


def band_paths(scene):
    p = scene["prefix"]
    with _lock:
        if p in _scene_cache:
            return _scene_cache[p]
    items, tok = [], None
    while True:
        q = {"prefix": p + "GRANULE/", "matchGlob": "**/IMG_DATA/R20m/*.jp2", "fields": "items(name),nextPageToken"}
        if tok:
            q["pageToken"] = tok
        d = _gcs(q)
        items += [i["name"] for i in d.get("items", [])]
        tok = d.get("nextPageToken")
        if not tok:
            break
    out = {}
    for n in items:
        for b, res in (("B04", "20m"), ("B8A", "20m"), ("SCL", "20m")):
            if n.endswith(f"_{b}_{res}.jp2"):
                out[b] = n
    out = out if {"B04", "B8A", "SCL"} <= set(out) else None
    with _lock:
        if len(_scene_cache) > 50000:
            _scene_cache.clear()
        _scene_cache[p] = out
    return out


def one_pass(scene, geom):
    row = dict(date=scene["time"].strftime("%Y-%m-%d"), sat=scene["sat"])
    paths = band_paths(scene)
    if not paths:
        return dict(row, status="missing")
    scl, in20 = fs.read_window(paths["SCL"], geom)
    vals = scl[in20]
    if vals.size == 0 or (vals == 0).all():
        return dict(row, status="nodata")
    clear20 = np.isin(scl, list(fs.CLEAR)) & in20
    frac = float(clear20.sum() / in20.sum())
    cloud = float(np.isin(vals, [8, 9, 10]).mean())
    water = float((vals == 6).mean())
    row.update(clear=round(frac, 2), cloud=round(cloud, 2), water=round(water, 2))
    if frac < MIN_CLEAR:
        return dict(row, status="cloudy")
    # 20 m red + narrow NIR: about 15x fewer bytes than the 10 m files, same grid as SCL
    b04, _ = fs.read_window(paths["B04"], geom, want_mask=False)
    b8a, _ = fs.read_window(paths["B8A"], geom, want_mask=False)
    red, nir = fs.refl(b04, scene["baseline"]), fs.refl(b8a, scene["baseline"])
    v = fs.nd(nir, red)[clear20]
    v = v[np.isfinite(v)]
    if v.size < 2:
        return dict(row, status="nodata")
    return dict(row, status="ok", ndvi=round(float(np.median(v)), 3), px=int(v.size))


def crop_window(today=None):
    today = today or dt.date.today()
    y = today.year - YEARS_BACK if today.month >= 7 else today.year - YEARS_BACK - 1
    return dt.date(y, 6, 1), today


class NotFarmland(Exception):
    """The pin has no usable imagery (open sea, outside coverage) or is water."""


def stream_passes(geom, deadline, cancel=None):
    """Yields ('meta', {...}) then ('pass', row) as each pass is read.

    A pin near a swath edge is seen by only one of the tile's two orbits;
    the other orbit's passes come back empty. Two probe passes per orbit
    find that out first, so the empty orbit is skipped (about half the work).
    """
    c = geom.centroid
    tile = fs.mgrs_tile(c.y, c.x)
    start, end = crop_window()
    scenes = [s for s in tile_scenes(tile) if start <= s["time"].date() <= end]
    by_orbit = {}
    for s in sorted(scenes, key=lambda s: s["time"], reverse=True):
        by_orbit.setdefault(s["orbit"], []).append(s)
    ex = cf.ThreadPoolExecutor(WORKERS)
    try:
        probes = {o: v[:3] for o, v in by_orbit.items()}
        pf = {ex.submit(one_pass, s, geom): o for o, v in probes.items() for s in v}
        empty = {o: 0 for o in probes}
        rows = []
        for f in cf.as_completed(pf, timeout=max(1, deadline - time.time())):
            try:
                r = f.result()
            except Exception as e:
                r = dict(status="error", error=str(e)[:80])
            rows.append(r)
            if r.get("status") in ("nodata", "missing"):
                empty[pf[f]] += 1
        keep = [o for o in by_orbit if empty[o] < len(probes[o])]
        if not keep:
            raise NotFarmland("nodata")
        wet = [r["water"] for r in rows if "water" in r]
        if wet and float(np.median(wet)) > 0.6:
            raise NotFarmland("water")
        rest = [s for o in keep for s in by_orbit[o][len(probes[o]):]]
        yield "meta", dict(tile=tile, passes=len(rest) + len(rows), orbits=len(keep),
                           start=start.isoformat(), end=end.isoformat())
        for r in rows:
            yield "pass", r
        futs = [ex.submit(one_pass, s, geom) for s in rest]
        for f in cf.as_completed(futs, timeout=max(1, deadline - time.time())):
            if cancel and cancel.is_set():
                break
            try:
                yield "pass", f.result()
            except Exception as e:
                yield "pass", dict(status="error", error=str(e)[:80])
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


# ------------------------------------------------------------------ seasons
def seasons(rows):
    ok = sorted([r for r in rows if r.get("status") == "ok"], key=lambda r: r["date"])
    if not ok:
        return []
    D = lambda s: dt.date.fromisoformat(s)
    first, today = D(ok[0]["date"]), dt.date.today()
    out = []
    for kind, label, a, b in fs.season_windows(range(first.year - 1, today.year + 1)):
        if a < first - dt.timedelta(days=5) or a > today:
            continue
        s = [r for r in ok if a <= D(r["date"]) <= b]
        pre = [r for r in ok if a - dt.timedelta(days=60) <= D(r["date"]) < a + dt.timedelta(days=20)]
        n = len(s)
        vals = np.array([r["ndvi"] for r in s]) if n else np.array([])
        peak = float(np.quantile(vals, 0.9)) if n >= 3 else (float(vals.max()) if n else None)
        pk = max(s, key=lambda r: r["ndvi"])["date"] if n else None
        base = min(r["ndvi"] for r in pre) if pre else (float(vals.min()) if n else 0.0)
        use = fs.classify(peak if n else 0, base, n)
        if b > today:
            use = "season under way"
        out.append(dict(kind=kind, season=label, start=a.isoformat(), end=b.isoformat(), clear=n,
                        peak=round(peak, 2) if peak is not None else None, peak_date=pk, use=use))
    return out


def crop_guess(sea, rows):
    """Timing clues only. Returns short text per season kind."""
    ok = [r for r in rows if r.get("status") == "ok"]
    notes = {}
    rabi = [s for s in sea if s["kind"] == "Rabi" and s["use"].startswith("cropped") and s["peak_date"]]
    if rabi:
        months = [int(s["peak_date"][5:7]) for s in rabi]
        late = sum(m in (2, 3) for m in months)
        early = sum(m in (12, 1) for m in months)
        if late >= early:
            notes["Rabi"] = "Peaks in Feb and stays green into March: wheat-like timing"
        else:
            notes["Rabi"] = "Peaks Dec-Jan and is done early: mustard, gram or a short winter crop"
    kh = [s for s in sea if s["kind"] == "Kharif" and s["use"].startswith("cropped") and s["peak_date"]]
    if kh:
        months = [int(s["peak_date"][5:7]) for s in kh]
        if sum(m >= 10 for m in months) > len(months) / 2:
            notes["Kharif"] = "Green until October: a long monsoon crop like paddy or arhar"
        else:
            notes["Kharif"] = "Peaks Aug-Sep: a monsoon crop (paddy, maize, bajra or pulses; timing alone can't tell which)"
    z = [s for s in sea if s["kind"] == "Zaid"]
    if z:
        crop = sum(s["use"].startswith("cropped") for s in z)
        notes["Zaid"] = (f"Summer crop in {crop} of {len(z)} years" if crop else
                         "Left bare every summer: room for a 65-day summer moong")
    return notes


def pulse_stats(rows, sea):
    ok = sorted([r for r in rows if r.get("status") == "ok"], key=lambda r: r["date"])
    if not ok:
        return {}
    g = max(ok, key=lambda r: r["ndvi"])
    done = [s for s in sea if s["use"] != "season under way" and s["clear"] > 0]
    cropped = [s for s in done if s["use"].startswith("cropped")]
    return dict(clear_passes=len(ok), greenest_date=g["date"], greenest_ndvi=g["ndvi"],
                seasons_seen=len(done), seasons_cropped=len(cropped),
                green_days_share=round(sum(r["ndvi"] >= 0.5 for r in ok) / len(ok), 2))


# ------------------------------------------------------------------ crops
_grid = None
SOILS = {  # texture -> (clay %, pH) defaults; pH can be overridden
    "sandy": (8, 7.2), "loam": (22, 7.5), "clay_loam": (32, 7.6), "clay": (50, 7.9),   # clay = black soil
}


def grid():
    global _grid
    if _grid is None:
        import pandas as pd
        z = np.load(os.path.join(ROOT, "khetpulse", "data", "climate_grid.npz"), allow_pickle=False)
        _grid = dict(z=z, crops=pd.read_csv(os.path.join(ROOT, "crops.csv")),
                     fields=list(z["fields"]), lats=z["lats"], lons=z["lons"])
    return _grid


def climate_at(lat, lon):
    G = grid()
    i = int(np.argmin(np.abs(G["lats"] - lat))); j = int(np.argmin(np.abs(G["lons"] - lon)))
    z = G["z"]
    summ = {k[4:]: round(float(z[k][i, j]), 1) for k in z.files if k.startswith("sum_")}
    summ["years"] = [int(x) for x in z["years"]]
    return i, j, summ


def rank(lat, lon, soil="loam", ph=None):
    import pandas as pd
    import suitability as S
    G = grid()
    clay, ph0 = SOILS.get(soil, SOILS["loam"])
    ph = ph0 if ph is None else float(ph)
    i, j, summ = climate_at(lat, lon)
    F = G["fields"]; sc = G["z"]["scores"][:, :, i, j]
    rows = []
    for ci, row in enumerate(G["crops"].itertuples()):
        v = dict(zip(F, sc[ci]))
        if not np.isfinite(v["temp_fit"]):
            continue
        temp = 100 * v["temp_fit"] - 2 * v["hot"] - 2 * v["cold"]
        wlog = S.WATERLOG_W[row.waterlog] * v["wet_frac"]
        soil_pen = (0 if row.ph_min <= ph <= row.ph_max else 30) + (0 if row.clay_min <= clay <= row.clay_max else 25)
        score = float(np.clip(temp - wlog - soil_pen, 0, 100))
        gross = row.yield_q_acre * row.price_rs_q + row.byproduct_rs_acre
        safe = row.yield_q_acre * row.price_rs_q * S.MARKET_K[row.market_risk] + row.byproduct_rs_acre - row.cost_rs_acre
        rows.append(dict(crop=row.crop, season=row.season, sow=row.sow_mmdd, days=int(row.days), score=round(score),
                         temp_fit=round(100 * v["temp_fit"]), hot_days=round(float(v["hot"]), 1),
                         wet_years=f"{int(v['wet_years'])}/{int(v['n_years'])}", soil_ok=soil_pen == 0,
                         water_use_mm=round(float(v["etc"])), rain_in_season_mm=round(float(v["rain"])),
                         irrigation_mm=round(float(v["irr"])), irrigation_mm_dry_year=round(float(v["irr_p90"])),
                         irrigations=round(float(v["irr"]) / 60, 1),
                         gross_rs_acre=round(gross), net_rs_acre=round(gross - row.cost_rs_acre),
                         expected_net_rs_acre=round(safe * score / 100), market_risk=row.market_risk,
                         price_basis=row.price_basis, note=row.note if isinstance(row.note, str) else ""))
    r = pd.DataFrame(rows)
    fit = r[r.score >= 40]                         # keep crops that suit the climate at least fairly
    try:
        rot = S.rotations(fit).head(6)
    except KeyError:                               # no season has a crop that fits: no plan to offer
        rot = pd.DataFrame()
    crops = r.sort_values(["season", "expected_net_rs_acre"], ascending=[True, False])
    return dict(climate=summ, soil=dict(texture=soil, clay=clay, ph=ph),
                crops=json.loads(crops.to_json(orient="records")),
                rotations=json.loads(rot.to_json(orient="records")))
