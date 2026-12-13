#!/usr/bin/env python3
"""Clues to WHICH crop grew on a field, from Sentinel-2 alone.

  python3 cropid.py --where "25.44, 81.84" --radius 30 --start 2019 --end 2026 --out cropid.csv

Reads two kinds of passes for every crop year:
  * monsoon (Jun 15 - Aug 31): standing water under a young crop
    (MNDWI = green vs SWIR above 0 while NDVI is still low) is the mark of
    transplanted paddy. Maize, millets, pulses are never flooded.
  * winter (Nov 20 - Feb 28): yellow flowers (NDYI = green vs blue, high
    while the crop is green) are the mark of mustard/rapeseed. Wheat,
    chickpea, lentil stay low.
Together with the season timing from fieldsat.py (sowing, peak, harvest)
these narrow the crop down. They are clues, not proof: a farmer's note or a
field photo settles it.
"""
import argparse, sys, os, concurrent.futures as cf
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fieldsat as fs
from location import to_polygon


def scene_row(scene, geom, kind):
    paths = fs.band_paths(scene)
    if not paths or not {"B02", "B03"} <= set(paths):
        return None
    scl, inside20 = fs.read_window(paths["SCL"], geom)
    clear20 = np.isin(scl, [4, 5, 6])
    inside = np.kron(inside20, np.ones((2, 2), bool))
    clear = np.kron(clear20, np.ones((2, 2), bool))
    bl = scene.get("baseline", 0)
    b = {k: fs.refl(fs.read_window(paths[k], geom, want_mask=False)[0], bl) for k in ("B02", "B03", "B04", "B08")}
    b11 = np.kron(fs.refl(fs.read_window(paths["B11"], geom, want_mask=False)[0], bl), np.ones((2, 2)))
    m = inside & clear
    if inside.sum() == 0 or m.sum() / inside.sum() < 0.8:
        return None
    f = lambda x: float(np.nanmean(x[m]))
    ndvi = (b["B08"] - b["B04"]) / (b["B08"] + b["B04"])
    mndwi = (b["B03"] - b11) / (b["B03"] + b11)
    ndyi = (b["B03"] - b["B02"]) / (b["B03"] + b["B02"])
    return dict(date=scene["time"].date().isoformat(), kind=kind, ndvi=round(f(ndvi), 3), mndwi=round(f(mndwi), 3),
                ndyi=round(f(ndyi), 3), water_frac=round(float(((mndwi > 0) & m).sum() / m.sum()), 2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--where", required=True)
    ap.add_argument("--radius", type=float, default=30)
    ap.add_argument("--start", type=int, default=2019)
    ap.add_argument("--end", type=int, default=2026)
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    geom, desc = to_polygon(a.where, a.radius)
    c = geom.centroid
    tile = fs.mgrs_tile(c.y, c.x)
    import datetime as dt
    D = lambda x: dt.date.fromisoformat(x)
    allsc = fs.list_scenes(tile, D(f"{a.start}-06-01"), D(f"{a.end + 1}-03-01"))
    jobs = []
    for y in range(a.start, a.end + 1):
        for kind, s, e in (("monsoon", f"{y}-06-15", f"{y}-08-31"), ("winter", f"{y}-11-20", f"{y+1}-02-28")):
            jobs += [(sc, kind) for sc in allsc if D(s) <= sc["time"].date() <= D(e)]
    rows = []
    with cf.ThreadPoolExecutor(a.workers) as ex:
        for r in ex.map(lambda j: _safe(scene_row, j[0], geom, j[1]), jobs):
            if r:
                rows.append(r)
    df = pd.DataFrame(rows).sort_values("date")
    df.to_csv(a.out, index=False)
    print(f"{desc}: {len(df)} clear passes of {len(jobs)} -> {a.out}", file=sys.stderr)


def _safe(f, *args):
    try:
        return f(*args)
    except Exception as e:
        print("skip", args[0].get("time"), e, file=sys.stderr)
        return None


if __name__ == "__main__":
    main()
