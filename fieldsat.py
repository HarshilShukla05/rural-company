#!/usr/bin/env python3
"""fieldsat: season-by-season crop history for one field from free Sentinel-2 data.

Source: Google Cloud public bucket gcp-public-data-sentinel-2 (Sentinel-2 L2A,
surface reflectance), read anonymously. Only a small window around the field is
downloaded from each scene.

Usage:
  python3 fieldsat.py run "25.4400, 81.8400" --out out/        # any pin, Maps link, corners or file
  python3 fieldsat.py fetch  --field field.geojson --out data/obs.csv [--start 2019-01-01] [--workers 8]
  python3 fieldsat.py report --obs data/obs.csv --out report/

field.geojson: a GeoJSON Polygon (or Feature / FeatureCollection with one polygon)
in WGS84 lon/lat.
"""
import argparse, concurrent.futures as cf, csv, datetime as dt, json, os, re, sys, time
import urllib.parse, urllib.request

os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".jp2")
os.environ.setdefault("GDAL_HTTP_MULTIRANGE", "YES")
os.environ.setdefault("GDAL_HTTP_MAX_RETRY", "4")
os.environ.setdefault("GDAL_HTTP_RETRY_DELAY", "2")
os.environ.setdefault("GDAL_CACHEMAX", "128")

import numpy as np
import warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)
warnings.filterwarnings("ignore", message=".*no geotransform.*")

BUCKET = "gcp-public-data-sentinel-2"
API = f"https://storage.googleapis.com/storage/v1/b/{BUCKET}/o"
HTTP = f"/vsicurl/https://storage.googleapis.com/{BUCKET}/"

# Sentinel-2 Scene Classification (SCL) classes we trust as clear ground.
CLEAR = {4, 5, 6}  # vegetation, bare soil, water
SCL_NAMES = {0: "nodata", 1: "saturated", 2: "dark/topo shadow", 3: "cloud shadow", 4: "vegetation",
             5: "bare soil", 6: "water", 7: "unclassified", 8: "cloud medium", 9: "cloud high",
             10: "thin cirrus", 11: "snow"}


# ---------------------------------------------------------------- field input
def load_field(spec, pin_radius_m=35.0):
    """Any location: file, Maps link, pin, corners. See location.py."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from location import to_polygon
    geom, desc = to_polygon(spec, pin_radius_m)
    print(f"location: {desc}", file=sys.stderr)
    return geom


def field_area_m2(geom):
    from pyproj import Geod
    return abs(Geod(ellps="WGS84").geometry_area_perimeter(geom)[0])


def mgrs_tile(lat, lon):
    import mgrs
    return mgrs.MGRS().toMGRS(lat, lon, MGRSPrecision=0)  # e.g. 44RMP


# ------------------------------------------------------------- bucket listing
def gcs_list(prefix, delimiter="/"):
    prefixes, items, tok = [], [], None
    while True:
        q = {"prefix": prefix, "delimiter": delimiter, "maxResults": "1000",
             "fields": "prefixes,items(name),nextPageToken"}
        if tok:
            q["pageToken"] = tok
        for attempt in range(5):
            try:
                with urllib.request.urlopen(API + "?" + urllib.parse.urlencode(q), timeout=60) as r:
                    d = json.load(r)
                break
            except Exception:
                if attempt == 4:
                    raise
                time.sleep(2 ** attempt)
        prefixes += d.get("prefixes", [])
        items += [i["name"] for i in d.get("items", [])]
        tok = d.get("nextPageToken")
        if not tok:
            return prefixes, items


SAFE_RE = re.compile(r"(S2[ABC])_MSIL2A_(\d{8}T\d{6})_N(\d{4})_R(\d{3})_T(\w{5})_(\d{8}T\d{6})\.SAFE/$")


def list_scenes(tile, start, end):
    """One entry per sensing time; keeps the newest processing of each."""
    pre = f"L2/tiles/{tile[:2]}/{tile[2]}/{tile[3:]}/"
    prefixes, _ = gcs_list(pre)
    best = {}
    for p in prefixes:
        m = SAFE_RE.search(p)
        if not m:
            continue
        sat, sens, base, orbit, _, proc = m.groups()
        t = dt.datetime.strptime(sens, "%Y%m%dT%H%M%S")
        if not (start <= t.date() <= end):
            continue
        key = sens
        cand = dict(prefix=p, sat=sat, time=t, baseline=int(base), orbit=orbit, proc=proc)
        if key not in best or (cand["baseline"], proc) > (best[key]["baseline"], best[key]["proc"]):
            best[key] = cand
    return sorted(best.values(), key=lambda s: s["time"])


def band_paths(scene):
    gran, _ = gcs_list(scene["prefix"] + "GRANULE/")
    if not gran:
        return None
    _, items = gcs_list(gran[0] + "IMG_DATA/", delimiter="")
    out = {}
    for n in items:
        for b, res in (("B02", "10m"), ("B03", "10m"), ("B04", "10m"), ("B08", "10m"),
                       ("B8A", "20m"), ("B11", "20m"), ("SCL", "20m")):
            if n.endswith(f"_{b}_{res}.jp2"):
                out[b] = n
    need = {"B04", "B08", "B8A", "B11", "SCL"}
    return out if need <= set(out) else None


# ------------------------------------------------------------------- reading
def grid_window(src, geom_native, pad_m):
    """Window on a 20 m grid (shared origin across bands), scaled to this band's resolution,
    so 10 m and 20 m windows line up exactly (one 20 m pixel = 2x2 10 m pixels)."""
    import math
    from rasterio.windows import Window
    ox, oy = src.transform.c, src.transform.f
    f = int(round(20 / src.res[0]))
    minx, miny, maxx, maxy = geom_native.bounds
    c0 = math.floor((minx - pad_m - ox) / 20)
    c1 = math.ceil((maxx + pad_m - ox) / 20)
    r0 = math.floor((oy - (maxy + pad_m)) / 20)
    r1 = math.ceil((oy - (miny - pad_m)) / 20)
    return Window(c0 * f, r0 * f, (c1 - c0) * f, (r1 - r0) * f)


def read_window(path, geom_wgs, pad_m=30, want_mask=True):
    """Returns (array, mask_inside_field) for the field's bounding window."""
    import rasterio
    from rasterio.features import geometry_mask
    from shapely.ops import transform as shp_transform
    from pyproj import Transformer
    with rasterio.open(HTTP + path) as src:
        tr = Transformer.from_crs(4326, src.crs, always_xy=True)
        g = shp_transform(tr.transform, geom_wgs)
        w = grid_window(src, g, pad_m)
        a = src.read(1, window=w, boundless=True, fill_value=0)
        if not want_mask:
            return a, None
        wt = src.window_transform(w)
        inside = ~geometry_mask([g.__geo_interface__], out_shape=a.shape, transform=wt, all_touched=False)
        if inside.sum() == 0:  # very small field: fall back to touched pixels
            inside = ~geometry_mask([g.__geo_interface__], out_shape=a.shape, transform=wt, all_touched=True)
    return a, inside


def refl(a, baseline):
    """DN -> surface reflectance (0..1). Baseline 04.00+ carries a +1000 offset."""
    a = a.astype("float64")
    off = 1000.0 if baseline >= 400 else 0.0
    r = (a - off) / 10000.0
    r[a == 0] = np.nan
    return r


def nd(a, b):
    with np.errstate(divide="ignore", invalid="ignore"):
        return (a - b) / (a + b)


def process_scene(scene, geom, min_clear):
    row = dict(date=scene["time"].strftime("%Y-%m-%d"), time=scene["time"].isoformat(),
               sat=scene["sat"], orbit=scene["orbit"], baseline=scene["baseline"])
    paths = band_paths(scene)
    if not paths:
        return dict(row, status="missing_bands")
    scl, inside20 = read_window(paths["SCL"], geom)
    vals = scl[inside20]
    if vals.size == 0 or (vals == 0).all():
        return dict(row, status="no_data")
    clear20 = np.isin(scl, list(CLEAR)) & inside20
    frac = clear20.sum() / inside20.sum()
    classes = {SCL_NAMES[int(k)]: int(v) for k, v in zip(*np.unique(vals, return_counts=True))}
    row.update(clear_frac=round(float(frac), 3), scl=json.dumps(classes))
    if frac < min_clear:
        return dict(row, status="cloudy")
    b04, in10 = read_window(paths["B04"], geom)
    b08, _ = read_window(paths["B08"], geom)
    b8a, _ = read_window(paths["B8A"], geom)
    b11, _ = read_window(paths["B11"], geom)
    # 20 m clear mask -> 10 m grid (each 20 m pixel covers 2x2 10 m pixels)
    clear10 = np.kron(np.isin(scl, list(CLEAR)), np.ones((2, 2), bool))
    assert clear10.shape == b04.shape, (clear10.shape, b04.shape)
    m10 = in10 & clear10
    m20 = clear20
    red, nir = refl(b04, scene["baseline"]), refl(b08, scene["baseline"])
    n8a, swir = refl(b8a, scene["baseline"]), refl(b11, scene["baseline"])
    ndvi = nd(nir, red)[m10]
    ndmi = nd(n8a, swir)[m20]
    ndvi, ndmi = ndvi[np.isfinite(ndvi)], ndmi[np.isfinite(ndmi)]
    if ndvi.size == 0:
        return dict(row, status="no_valid_pixels")
    row.update(status="ok", n_px=int(ndvi.size), ndvi=round(float(np.median(ndvi)), 4),
               ndvi_p10=round(float(np.percentile(ndvi, 10)), 4), ndvi_p90=round(float(np.percentile(ndvi, 90)), 4),
               ndvi_sd=round(float(np.std(ndvi)), 4),
               ndmi=round(float(np.median(ndmi)), 4) if ndmi.size else None,
               red=round(float(np.nanmedian(red[m10])), 4), nir=round(float(np.nanmedian(nir[m10])), 4))
    return row


def cmd_fetch(args):
    geom = load_field(args.field, getattr(args, 'radius', 35.0))
    c = geom.centroid
    tile = args.tile or mgrs_tile(c.y, c.x)
    area = field_area_m2(geom)
    print(f"field area {area:,.0f} m2 ({area/4046.86:.2f} acre), centroid {c.y:.5f},{c.x:.5f}, tile {tile}", file=sys.stderr)
    start = dt.date.fromisoformat(args.start)
    end = dt.date.fromisoformat(args.end) if args.end else dt.date.today()
    scenes = list_scenes(tile, start, end)
    print(f"{len(scenes)} scenes {start}..{end}", file=sys.stderr)
    done = set()
    if os.path.exists(args.out) and not args.fresh:
        with open(args.out) as f:
            done = {r["time"] for r in csv.DictReader(f) if r.get("status") not in ("error",)}
    todo = [s for s in scenes if s["time"].isoformat() not in done]
    print(f"{len(todo)} to process", file=sys.stderr)
    fields = ["date", "time", "sat", "orbit", "baseline", "status", "clear_frac", "n_px", "ndvi", "ndvi_p10",
              "ndvi_p90", "ndvi_sd", "ndmi", "red", "nir", "scl", "error"]
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    rows = []
    if done:
        with open(args.out) as f:
            rows = [r for r in csv.DictReader(f) if r.get("status") != "error"]
    n = 0
    with cf.ThreadPoolExecutor(args.workers) as ex:
        futs = {ex.submit(process_scene, s, geom, args.min_clear): s for s in todo}
        for fu in cf.as_completed(futs):
            s = futs[fu]
            try:
                r = fu.result()
            except Exception as e:
                r = dict(date=s["time"].strftime("%Y-%m-%d"), time=s["time"].isoformat(), sat=s["sat"],
                         orbit=s["orbit"], baseline=s["baseline"], status="error", error=str(e)[:200])
            rows.append(r)
            n += 1
            if n % 50 == 0:
                print(f"  {n}/{len(todo)}", file=sys.stderr)
                _write(args.out, fields, rows)
    _write(args.out, fields, rows)
    ok = sum(1 for r in rows if r.get("status") == "ok")
    print(f"wrote {args.out}: {len(rows)} scenes, {ok} clear", file=sys.stderr)


def _write(path, fields, rows):
    rows = sorted(rows, key=lambda r: r["time"])
    tmp = path + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


# -------------------------------------------------------------------- report
# North Indian (UP) cropping seasons. Windows are where the crop's green peak
# normally falls, not the full sowing-to-harvest span.
SEASONS = [
    # name, label year offset, (start month, day), (end month, day), peak window note
    ("Rabi", (12, 1), (3, 20), "winter crop, sown Oct-Dec, harvested Mar-Apr (wheat, mustard, gram, lentil)"),
    ("Zaid", (4, 15), (6, 15), "summer crop between rabi harvest and monsoon (moong, urad, vegetables, fodder)"),
    ("Kharif", (7, 15), (10, 20), "monsoon crop, sown Jun-Jul, harvested Sep-Nov (paddy, bajra, jowar, urad, arhar)"),
]


def season_windows(years):
    out = []
    for y in years:
        out.append(("Kharif", f"Kharif {y}", dt.date(y, 7, 15), dt.date(y, 10, 20)))
        out.append(("Rabi", f"Rabi {y}-{str(y+1)[2:]}", dt.date(y, 12, 1), dt.date(y + 1, 3, 20)))
        out.append(("Zaid", f"Zaid {y+1}", dt.date(y + 1, 4, 15), dt.date(y + 1, 6, 15)))
    return out


def classify(peak, base, n):
    if n == 0:
        return "no clear image"
    if peak >= 0.55:
        return "cropped"
    if peak >= 0.40:
        return "cropped (weak or partial)" if peak - base >= 0.15 else "sparse cover"
    if peak >= 0.28:
        return "sparse cover / weeds"
    return "fallow (bare)"


def health_label(peak, ref):
    if ref is None or not np.isfinite(ref):
        return ""
    d = peak - ref
    if d >= 0.05:
        return "above usual"
    if d <= -0.08:
        return "below usual"
    return "usual"


def cmd_report(args):
    import pandas as pd
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates

    df = pd.read_csv(args.obs, parse_dates=["date"])
    allscenes = df.copy()
    df = df[df.status == "ok"].copy()
    df = df[df.n_px >= max(3, args.min_px)]
    df = df.sort_values("date")
    os.makedirs(args.out, exist_ok=True)
    years = sorted(set(df.date.dt.year))
    wins = season_windows(range(years[0] - 1, years[-1] + 1))
    rows = []
    for kind, label, a, b in wins:
        s = df[(df.date.dt.date >= a) & (df.date.dt.date <= b)]
        # pre-season baseline: lowest NDVI in the 60 days before the window
        pre = df[(df.date.dt.date >= a - dt.timedelta(days=60)) & (df.date.dt.date < a + dt.timedelta(days=20))]
        allin = allscenes[(allscenes.date.dt.date >= a) & (allscenes.date.dt.date <= b)]
        if len(allin) == 0 or a < df.date.min().date() - dt.timedelta(days=5):
            continue  # season starts before our data does
        if b > dt.date.today():
            status_note = "in progress"
        else:
            status_note = ""
        n = len(s)
        peak = float(s.ndvi.quantile(0.9)) if n >= 3 else (float(s.ndvi.max()) if n else np.nan)
        peak_date = s.loc[s.ndvi.idxmax(), "date"].date() if n else None
        base = float(pre.ndvi.min()) if len(pre) else (float(s.ndvi.min()) if n else np.nan)
        green_days = int((s.ndvi >= 0.5).sum())
        rows.append(dict(kind=kind, season=label, start=a, end=b, clear_images=n, scenes=len(allin),
                         peak_ndvi=round(peak, 2) if n else None, peak_date=peak_date,
                         base_ndvi=round(base, 2) if np.isfinite(base) else None,
                         ndmi_at_peak=round(float(s.loc[s.ndvi.idxmax(), "ndmi"]), 2) if n else None,
                         use=classify(peak if n else 0, base if np.isfinite(base) else 0, n),
                         note=status_note))
    st = pd.DataFrame(rows)
    # health vs. this field's own median for the same season type (cropped seasons only)
    for kind in ("Rabi", "Kharif", "Zaid"):
        sel = (st.kind == kind) & st.use.str.startswith("cropped") & (st.note == "")
        ref = st.loc[sel, "peak_ndvi"].median() if sel.sum() >= 2 else np.nan
        st.loc[st.kind == kind, "season_median"] = ref
        st.loc[sel, "vs_usual"] = [health_label(p, ref) for p in st.loc[sel, "peak_ndvi"]]
    if "vs_usual" not in st:
        st["vs_usual"] = ""
    st["vs_usual"] = st["vs_usual"].astype(object).where(st["vs_usual"].notna(), "")
    st.loc[st.note == "in progress", "use"] = "season under way"
    st.to_csv(os.path.join(args.out, "seasons.csv"), index=False)

    # ---- chart 1: full NDVI time series with season bands
    fig, ax = plt.subplots(figsize=(13, 4.2), dpi=150)
    colors = {"Rabi": "#4C78A8", "Kharif": "#54A24B", "Zaid": "#E45756"}
    for _, r in st.iterrows():
        ax.axvspan(r.start, r.end, color=colors[r.kind], alpha=0.08, lw=0)
    ax.plot(df.date, df.ndvi, "-", color="#999", lw=0.6, alpha=0.6)
    ax.scatter(df.date, df.ndvi, s=9, color="#1f3b2d", zorder=3)
    roll = df.set_index("date").ndvi.rolling("20D", center=True).median()
    ax.plot(roll.index, roll.values, color="#2E7D32", lw=1.8, label="20-day median")
    ax.axhline(0.55, color="#2E7D32", ls=":", lw=0.8)
    ax.axhline(0.28, color="#8D6E63", ls=":", lw=0.8)
    ax.text(df.date.min(), 0.56, " crop canopy", fontsize=7, color="#2E7D32", va="bottom")
    ax.text(df.date.min(), 0.27, " bare soil below", fontsize=7, color="#8D6E63", va="top")
    from matplotlib.patches import Patch
    ax.legend(handles=[Patch(color=c, alpha=0.3, label=k) for k, c in colors.items()] +
              [plt.Line2D([], [], color="#2E7D32", lw=1.8, label="20-day median")],
              loc="upper left", fontsize=7, ncol=4, frameon=False)
    ax.set_ylim(-0.05, 0.95)
    ax.set_ylabel("NDVI (green cover)")
    ax.xaxis.set_major_locator(mdates.YearLocator())
    ax.xaxis.set_minor_locator(mdates.MonthLocator((4, 7, 10)))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    ax.grid(axis="x", which="major", color="#ddd", lw=0.6)
    ax.spines[["top", "right"]].set_visible(False)
    ax.set_title(args.title or "Field green cover from Sentinel-2, every clear pass", fontsize=10, loc="left")
    fig.tight_layout()
    fig.savefig(os.path.join(args.out, "ndvi_timeseries.png"))
    plt.close(fig)

    # ---- chart 2: peak NDVI per season, grouped by year
    fig, ax = plt.subplots(figsize=(9, 3.6), dpi=150)
    sub = st[st.clear_images > 0].copy()
    # crop year runs Jul-Jun: Kharif Y, Rabi Y-(Y+1), Zaid Y+1 all belong to year Y
    sub["yr"] = [int(re.search(r"(\d{4})", s).group(1)) - (1 if k == "Zaid" else 0)
                 for s, k in zip(sub.season, sub.kind)]
    order = {"Kharif": 0, "Rabi": 1, "Zaid": 2}
    yrs = sorted(set(sub.yr))
    for _, r in sub.iterrows():
        x = yrs.index(r.yr) + (order[r.kind] - 1) * 0.27
        ax.bar(x, r.peak_ndvi, width=0.25, color=colors[r.kind], alpha=0.35 if r.note else 0.9)
    ax.set_xticks(range(len(yrs)))
    ax.set_xticklabels([f"{y}-{str(y+1)[2:]}" for y in yrs], fontsize=8)
    ax.axhline(0.55, color="#2E7D32", ls=":", lw=0.8)
    ax.set_ylabel("peak NDVI")
    ax.set_ylim(0, 0.95)
    ax.legend(handles=[Patch(color=c, label=k) for k, c in colors.items()], fontsize=7, frameon=False, ncol=3)
    ax.spines[["top", "right"]].set_visible(False)
    ax.set_title("Peak green cover each season (crop year Jul-Jun)", fontsize=10, loc="left")
    fig.tight_layout()
    fig.savefig(os.path.join(args.out, "season_peaks.png"))
    plt.close(fig)
    print(st[["season", "clear_images", "peak_ndvi", "peak_date", "base_ndvi", "use", "vs_usual", "note"]].to_string(index=False))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)
    q = sp.add_parser("run", help="fetch + report for any location in one go")
    q.add_argument("where", help="pin, Google Maps link, corners, or a GeoJSON/KML file")
    q.add_argument("--out", required=True)
    q.add_argument("--start", default="2019-01-01")
    q.add_argument("--radius", type=float, default=35.0, help="circle radius when only a pin is given (m)")
    q.add_argument("--workers", type=int, default=12)
    q.add_argument("--title")
    f = sp.add_parser("fetch")
    f.add_argument("--radius", type=float, default=35.0)
    f.add_argument("--field", required=True, help="GeoJSON polygon file, or lat,lon[,radius_m] for a pin")
    f.add_argument("--out", required=True)
    f.add_argument("--start", default="2019-01-01")
    f.add_argument("--end")
    f.add_argument("--tile", help="override MGRS tile, e.g. 44RMP")
    f.add_argument("--workers", type=int, default=8)
    f.add_argument("--min-clear", type=float, default=0.8)
    f.add_argument("--fresh", action="store_true")
    r = sp.add_parser("report")
    r.add_argument("--obs", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--title")
    r.add_argument("--min-px", type=int, default=3)
    a = p.parse_args()
    if a.cmd == "run":
        obs = os.path.join(a.out, "obs.csv")
        cmd_fetch(argparse.Namespace(field=a.where, out=obs, start=a.start, end=None, tile=None, workers=a.workers,
                                     min_clear=0.8, fresh=False, radius=a.radius))
        cmd_report(argparse.Namespace(obs=obs, out=a.out, title=a.title, min_px=3))
    elif a.cmd == "fetch":
        cmd_fetch(a)
    else:
        cmd_report(a)


if __name__ == "__main__":
    main()
