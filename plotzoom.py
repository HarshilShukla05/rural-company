#!/usr/bin/env python3
"""plotzoom: close-up of one plot inside an areascan, and how it compares with the
farmland around it each season.

python3 plotzoom.py --area village/area --where "25.4400, 81.8400" --radius 30 --out myplot/
"""
import argparse, json, os, sys, warnings

warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import fieldsat as fs
from location import parse_points
from areascan import square, true_colour


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", required=True)
    ap.add_argument("--where", required=True)
    ap.add_argument("--radius", type=float, default=30)
    ap.add_argument("--half", type=float, default=200, help="half-width of the close-up, metres")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    meta = json.load(open(os.path.join(a.area, "area_summary.json")))
    clat, clon = meta["centre"]
    R = meta["radius_m"]
    lat, lon = parse_points(a.where)[0]
    from pyproj import Transformer
    fwd = Transformer.from_crs(4326, f"+proj=aeqd +lat_0={clat} +lon_0={clon} +units=m", always_xy=True)
    px, py = fwd.transform(lon, lat)  # plot centre in metres from area centre
    recs = list(np.load(os.path.join(a.area, "passes.npz"), allow_pickle=True)["recs"])
    H, W = recs[0]["ndvi"].shape
    res = 2 * R / W
    col = lambda x: int((x + R) / res)
    row = lambda y: int((R - y) / res)
    yy, xx = np.mgrid[0:H, 0:W]
    xm, ym = -R + (xx + 0.5) * res, R - (yy + 0.5) * res
    plot_mask = (xm - px) ** 2 + (ym - py) ** 2 <= a.radius ** 2

    # same farmland mask and season windows as areascan
    import datetime as dt
    today = dt.date.today()
    cy = today.year if today.month >= 7 else today.year - 1
    wins = [w for w in fs.season_windows(range(cy - 2, cy + 1)) if w[2] <= today and w[2] >= recs[0]["time"].date() - dt.timedelta(days=30)]
    peaks = []
    for kind, label, s0, s1 in wins:
        st = [r["ndvi"] for r in recs if s0 <= r["time"].date() <= s1]
        if not st:
            continue
        st = np.stack(st)
        with np.errstate(all="ignore"):
            pk = np.nanpercentile(st, 90, axis=0) if len(st) >= 4 else np.nanmax(st, axis=0)
        peaks.append((label, pk, s1 > today))
    done = [p for p in peaks if not p[2]]
    with np.errstate(all="ignore"):
        anypeak = np.nanmax(np.stack([p[1] for p in done]), axis=0)
        low = np.nanpercentile(np.stack([r["ndvi"] for r in recs]), 5, axis=0)
    farmland = (anypeak >= 0.55) & (low <= 0.30)
    rows = []
    for label, pk, inprog in peaks:
        mine = float(np.nanmedian(pk[plot_mask]))
        others = pk[farmland & ~plot_mask & np.isfinite(pk)]
        cropped = others[others >= 0.5]
        rows.append(dict(season=label + (" (so far)" if inprog else ""), plot_peak=round(mine, 2),
                         village_cropped_median=round(float(np.median(cropped)), 2) if cropped.size else None,
                         percentile_among_village=round(float((others < mine).mean() * 100)) if others.size else None))
    json.dump(dict(pin=[lat, lon], radius_m=a.radius, seasons=rows), open(os.path.join(a.out, "vs_village.json"), "w"), indent=1)

    # close-up figure: true colour + last few season maps, circle on each
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Circle
    best = max(recs[-40:], key=lambda r: (r["clear_frac"], r["time"]))
    rgb = true_colour(best, square(clat, clon, R))
    r0, r1 = row(py + a.half), row(py - a.half)
    c0, c1 = col(px - a.half), col(px + a.half)
    ext = [-a.half, a.half, -a.half, a.half]
    show = [("True colour " + best["time"].strftime("%d %b %Y"), rgb[r0:r1, c0:c1], None)] + \
           [(lab + (" (so far)" if ip else ""), pk[r0:r1, c0:c1], "ndvi") for lab, pk, ip in peaks[-4:]]
    fig, axes = plt.subplots(1, len(show), figsize=(3 * len(show), 3.4), dpi=150, layout="constrained")
    for ax, (t, img, kind) in zip(axes, show):
        if kind:
            im = ax.imshow(img, extent=ext, cmap="RdYlGn", vmin=0.05, vmax=0.85)
        else:
            ax.imshow(img, extent=ext)
        ax.add_patch(Circle((0, 0), a.radius, fill=False, ec="#00e5ff" if not kind else "black", lw=1.6))
        ax.set_xticks([]); ax.set_yticks([])
        ax.set_title(t, fontsize=8)
    fig.colorbar(im, ax=axes.tolist(), shrink=0.7).set_label("peak NDVI", fontsize=7)
    fig.suptitle(f"Your plot pin (circle = {a.radius:.0f} m) in a {2*a.half:.0f} m square", fontsize=9)
    fig.savefig(os.path.join(a.out, "plot_zoom.png"), bbox_inches="tight")
    print(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
