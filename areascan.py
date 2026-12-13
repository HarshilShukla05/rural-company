#!/usr/bin/env python3
"""areascan: season-by-season crop map of the area around any location.

Gives a landowner (or a field agent) a picture of every field near a pin:
which ones were cropped each season, and a labelled grid on a true-colour
image so a person can point at their own plot ("my field is in cell D5").

Usage:
  python3 areascan.py --where "25.4400° N, 81.8400° E" --radius 1000 --out area/ [--years 2]
"""
import argparse, concurrent.futures as cf, datetime as dt, json, os, sys
import warnings

warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import fieldsat as fs
from location import parse_points, from_maps_url


def square(lat, lon, half_m):
    from pyproj import Transformer
    from shapely.geometry import box
    from shapely.ops import transform as T
    back = Transformer.from_crs(f"+proj=aeqd +lat_0={lat} +lon_0={lon} +units=m", 4326, always_xy=True).transform
    return T(back, box(-half_m, -half_m, half_m, half_m))


def scene_arrays(scene, geom):
    paths = fs.band_paths(scene)
    if not paths:
        return None
    scl, _ = fs.read_window(paths["SCL"], geom, pad_m=0, want_mask=False)
    if (scl == 0).mean() > 0.5:
        return None  # outside this orbit's swath
    clear = np.isin(scl, list(fs.CLEAR))
    if clear.mean() < 0.15:
        return dict(time=scene["time"], clear_frac=float(clear.mean()))
    b04, _ = fs.read_window(paths["B04"], geom, pad_m=0, want_mask=False)
    b08, _ = fs.read_window(paths["B08"], geom, pad_m=0, want_mask=False)
    c10 = np.kron(clear, np.ones((2, 2), bool))
    red, nir = fs.refl(b04, scene["baseline"]), fs.refl(b08, scene["baseline"])
    ndvi = fs.nd(nir, red).astype("float32")
    ndvi[~c10] = np.nan
    return dict(time=scene["time"], clear_frac=float(clear.mean()), ndvi=ndvi, paths=paths,
                baseline=scene["baseline"])


def true_colour(rec, geom):
    p = rec["paths"]
    bands = []
    for b in ("B04", "B03", "B02"):
        a, _ = fs.read_window(p[b], geom, pad_m=0, want_mask=False)
        bands.append(fs.refl(a, rec["baseline"]))
    rgb = np.dstack(bands)
    rgb = np.clip(rgb / 0.25, 0, 1) ** (1 / 1.6)  # simple stretch for haze-free look
    return np.nan_to_num(rgb)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--where", required=True, help="pin, Google Maps link, or coordinates text")
    ap.add_argument("--radius", type=float, default=1000, help="half-width of the square, metres")
    ap.add_argument("--years", type=int, default=2, help="complete crop years to map, plus the current one")
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--reuse", action="store_true", help="reuse passes.npz from a previous run")
    ap.add_argument("--grid", type=float, default=250, help="grid cell size on the reference image, metres")
    a = ap.parse_args()

    w = a.where.strip()
    pts = from_maps_url(w) if w.startswith("http") else parse_points(w)
    lat, lon = pts[0] if len(pts) == 1 else (np.mean([p[0] for p in pts]), np.mean([p[1] for p in pts]))
    geom = square(lat, lon, a.radius)
    tile = fs.mgrs_tile(lat, lon)
    today = dt.date.today()
    cy = today.year if today.month >= 7 else today.year - 1  # current crop year starts in July
    first = cy - a.years
    wins = [x for x in fs.season_windows(range(first, cy + 1)) if x[2] <= today]
    start = min(x[2] for x in wins)
    scenes = fs.list_scenes(tile, start, today)
    print(f"centre {lat:.5f},{lon:.5f} tile {tile}: {len(scenes)} scenes since {start}", file=sys.stderr)
    os.makedirs(a.out, exist_ok=True)

    cache = os.path.join(a.out, "passes.npz")
    recs = []
    if a.reuse and os.path.exists(cache):
        z = np.load(cache, allow_pickle=True)
        recs = list(z["recs"])
        scenes = []
    with cf.ThreadPoolExecutor(a.workers) as ex:
        for i, r in enumerate(ex.map(lambda s: _safe(scene_arrays, s, geom), scenes)):
            if r is not None and "ndvi" in r:
                recs.append(r)
            if (i + 1) % 50 == 0:
                print(f"  {i+1}/{len(scenes)}", file=sys.stderr)
    recs.sort(key=lambda r: r["time"])
    if not (a.reuse and os.path.exists(cache)):
        np.savez_compressed(cache, recs=np.array(recs, dtype=object))
    print(f"{len(recs)} usable passes", file=sys.stderr)

    # per-season peak greenness (90th percentile of clear passes, per pixel)
    shape = recs[0]["ndvi"].shape
    maps, stats = [], []
    for kind, label, s0, s1 in wins:
        stack = [r["ndvi"] for r in recs if s0 <= r["time"].date() <= s1]
        if not stack:
            continue
        st = np.stack(stack)
        n_obs = np.isfinite(st).sum(0)
        with np.errstate(all="ignore"):
            peak = np.nanpercentile(st, 90, axis=0) if len(stack) >= 4 else np.nanmax(st, axis=0)
        peak[n_obs == 0] = np.nan
        maps.append((kind, label, peak, s1 > today, len(stack)))

    # cropland: reached crop canopy (>=0.55) in some completed season AND went bare at some point
    # (fields are harvested; tree groves, orchards and village greenery stay green all year).
    done = [m for m in maps if not m[3]]
    anypeak = np.nanmax(np.stack([m[2] for m in done]), axis=0)
    with np.errstate(all="ignore"):
        low = np.nanpercentile(np.stack([r["ndvi"] for r in recs]), 5, axis=0)
    cropland = (anypeak >= 0.55) & (low <= 0.30)
    for kind, label, peak, inprog, n in maps:
        valid = cropland & np.isfinite(peak)
        share = float((peak[valid] >= 0.5).mean()) if valid.any() else float("nan")
        stats.append(dict(season=label, passes=n, cropped_share_of_farmland=round(share, 3),
                          median_peak_ndvi=round(float(np.nanmedian(peak[valid])), 3) if valid.any() else None,
                          in_progress=inprog))

    # reference image: clearest recent pass
    best = max(recs[-40:], key=lambda r: (r["clear_frac"], r["time"]))
    rgb = true_colour(best, geom)

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    ext_m = [-a.radius, a.radius, -a.radius, a.radius]

    # Figure 1: reference image with grid labels
    fig, ax = plt.subplots(figsize=(8, 8), dpi=150)
    ax.imshow(rgb, extent=ext_m, origin="upper")
    ncell = int(np.ceil(2 * a.radius / a.grid - 1e-6))
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    for k in range(ncell + 1):
        v = -a.radius + k * a.grid
        ax.axvline(v, color="white", lw=0.5, alpha=0.6)
        ax.axhline(v, color="white", lw=0.5, alpha=0.6)
    for i in range(ncell):
        for j in range(ncell):
            x = -a.radius + (j + 0.5) * a.grid
            y = a.radius - (i + 0.5) * a.grid
            ax.text(x, y, f"{letters[j]}{i+1}", color="white", fontsize=6, ha="center", va="center", alpha=0.8)
    ax.plot(0, 0, marker="+", color="#ff3b30", ms=14, mew=2)
    ax.set_xlim(-a.radius, a.radius); ax.set_ylim(-a.radius, a.radius)
    ax.set_xticks([]); ax.set_yticks([])
    ax.set_title(f"Sentinel-2 true colour, {best['time']:%d %b %Y}. Grid cells {a.grid:.0f} m. Red + = your pin",
                 fontsize=9, loc="left")
    fig.tight_layout(); fig.savefig(os.path.join(a.out, "area_reference.png")); plt.close(fig)

    # Figure 2: season maps
    cols = 3
    rows = int(np.ceil(len(maps) / cols))
    fig, axes = plt.subplots(rows, cols, figsize=(cols * 3.2, rows * 3.3), dpi=150, layout="constrained")
    axes = np.atleast_1d(axes).ravel()
    for ax, (kind, label, peak, inprog, n) in zip(axes, maps):
        im = ax.imshow(peak, extent=ext_m, origin="upper", cmap="RdYlGn", vmin=0.05, vmax=0.85)
        ax.plot(0, 0, marker="+", color="black", ms=9, mew=1.5)
        ax.set_xticks([]); ax.set_yticks([])
        ax.set_title(f"{label}{' (so far)' if inprog else ''}", fontsize=9)
    for ax in axes[len(maps):]:
        ax.axis("off")
    cb = fig.colorbar(im, ax=axes.tolist(), shrink=0.5)
    cb.set_label("peak NDVI: red = bare, green = full crop", fontsize=8)
    fig.suptitle("Peak green cover each season around the pin (+)", fontsize=10)
    fig.savefig(os.path.join(a.out, "area_seasons.png"), bbox_inches="tight"); plt.close(fig)

    # farmland map figure
    fig, ax = plt.subplots(figsize=(5, 5), dpi=150)
    ax.imshow(rgb, extent=ext_m, origin="upper")
    ax.imshow(np.where(cropland, 1.0, np.nan), extent=ext_m, origin="upper", cmap="autumn", alpha=0.35, vmin=0, vmax=1)
    ax.set_xticks([]); ax.set_yticks([])
    ax.set_title("Tinted = farmland (cropped and harvested each year)", fontsize=8, loc="left")
    fig.tight_layout(); fig.savefig(os.path.join(a.out, "area_farmland.png")); plt.close(fig)

    meta = dict(centre=[lat, lon], radius_m=a.radius, tile=tile, reference_date=str(best["time"].date()),
                usable_passes=len(recs), farmland_pixels=int(cropland.sum()),
                farmland_share_of_area=round(float(cropland.mean()), 3), seasons=stats)
    json.dump(meta, open(os.path.join(a.out, "area_summary.json"), "w"), indent=1, default=str)
    print(json.dumps(meta, indent=1, default=str))


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception as e:
        print(f"  skip: {str(e)[:120]}", file=sys.stderr)
        return None


if __name__ == "__main__":
    main()
