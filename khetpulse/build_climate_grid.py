#!/usr/bin/env python3
"""One-time build: crop-climate grid for all of India from ERA5.

Reads ERA5 (Google's public ARCO copy) once for every 0.25 degree cell in
India's box and stores, for every cell and every crop in crops.csv, the
climate parts of the suitability score (the same maths as suitability.py).
The API then ranks crops for any pin with one array lookup, instead of
reading ~20 GB of ERA5 per request.

  python3 khetpulse/build_climate_grid.py --start 2014 --end 2021 --out khetpulse/data/climate_grid.npz
"""
import argparse, os, sys, time, concurrent.futures as cf
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import climate as C            # ERA5 chunk reader from the repo
import suitability as S        # same scoring maths

LAT0, LAT1, LON0, LON1 = 37.5, 6.0, 68.0, 97.5   # India box (lat descending like ERA5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=2014)
    ap.add_argument("--end", type=int, default=2021)
    ap.add_argument("--temp-every", type=int, default=2)
    ap.add_argument("--workers", type=int, default=48)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    i0, i1 = int((90 - LAT0) / 0.25), int((90 - LAT1) / 0.25) + 1
    j0, j1 = int(LON0 / 0.25), int(LON1 / 0.25) + 1
    lats = 90 - np.arange(i0, i1) * 0.25
    lons = np.arange(j0, j1) * 0.25
    t = C.times()
    pos = pd.Series(np.arange(len(t)), index=t)
    days = pd.date_range(f"{a.start}-01-01", f"{a.end}-12-30", freq="D")  # data ends 31 Dec {end}
    nd, ny, nx = len(days), i1 - i0, j1 - j0
    arr = {k: np.full((nd, ny, nx), np.nan, np.float32) for k in ("rain", "t00", "t06", "t12")}
    jobs = []
    for k, d in enumerate(days):
        jobs.append((k, "rain", "total_precipitation_24hr", int(pos[d + pd.Timedelta(days=1)])))
        if k % a.temp_every == 0:
            for hh, n in ((0, "t00"), (6, "t06"), (12, "t12")):
                jobs.append((k, n, "2m_temperature", int(pos[d + pd.Timedelta(hours=hh)])))
    metas = {v: C.zarray(v) for v in ("total_precipitation_24hr", "2m_temperature")}

    def one(job):
        k, n, v, ti = job
        g = C.read_chunk(v, (ti, 0, 0), metas[v])[0][i0:i1, j0:j1]
        arr[n][k] = g * 1000 if n == "rain" else g - 273.15
    t0 = time.time()
    with cf.ThreadPoolExecutor(a.workers) as ex:
        for c, _ in enumerate(ex.map(one, jobs), 1):
            if c % 500 == 0:
                print(f"{c}/{len(jobs)} {time.time()-t0:.0f}s", file=sys.stderr, flush=True)
    # fill temperature gaps day to day (same as pandas interpolate in suitability.load_climate)
    for n in ("t00", "t06", "t12"):
        x = arr[n].reshape(nd, -1)
        idx = np.arange(nd)
        ok = ~np.isnan(x[:, 0])
        x[:] = np.stack([np.interp(idx, idx[ok], x[ok, c]) for c in range(x.shape[1])], axis=1)
    tlow, thigh, rain = arr["t00"], np.maximum(arr["t06"], arr["t12"]), arr["rain"]
    tmean = (tlow + thigh) / 2
    doy = days.dayofyear.values
    ra = np.stack([S.ra_mm(la, doy) for la in lats], axis=1)[:, :, None]   # (nd, ny, 1)
    et0 = 0.0023 * ra * (tmean + 0.5 + 17.8) * np.sqrt(np.clip(thigh + 1 - tlow, 0, None))
    rain_eff = np.minimum(rain, 25) * 0.8
    r3 = np.concatenate([np.full((2, ny, nx), np.nan, np.float32), rain[2:] + rain[1:-1] + rain[:-2]])
    crops = pd.read_csv(os.path.join(os.path.dirname(HERE), "crops.csv"))
    years = range(a.start, a.end + 1)
    dix = pd.Series(np.arange(nd), index=days)
    fields = ["temp_fit", "hot", "cold", "wet_frac", "wet_years", "n_years", "etc", "rain", "irr", "irr_p90"]
    out = np.full((len(crops), len(fields), ny, nx), np.nan, np.float32)
    for ci, row in enumerate(crops.itertuples()):
        kc = S.kc_curve(int(row.days), row.kc_ini, row.kc_mid, row.kc_end)[:, None, None]
        per = {f: [] for f in ("fit", "hot", "cold", "wet", "etc", "rain", "irr")}
        for y in years:
            s, e = S.season_dates(row, y)
            if s not in dix.index or e not in dix.index:
                continue
            sl = slice(dix[s], dix[e] + 1)
            tm = tmean[sl]
            per["fit"].append(((tm >= row.t_min_opt) & (tm <= row.t_max_opt)).mean(0))
            per["hot"].append((thigh[sl] > row.t_kill_high).sum(0))
            per["cold"].append((tlow[sl] < 4).sum(0))
            per["wet"].append(np.nanmax(r3[sl], 0) > 120)
            etc = (et0[sl] * kc).sum(0) + row.extra_water_mm
            per["etc"].append(etc)
            per["rain"].append(rain[sl].sum(0))
            per["irr"].append(np.clip(etc - rain_eff[sl].sum(0), 0, None))
        P = {k: np.stack(v) for k, v in per.items()}
        out[ci] = np.stack([np.median(P["fit"], 0), P["hot"].mean(0), P["cold"].mean(0), P["wet"].mean(0),
                            P["wet"].sum(0), np.full((ny, nx), len(P["fit"])), np.median(P["etc"], 0),
                            np.median(P["rain"], 0), np.median(P["irr"], 0), np.quantile(P["irr"], 0.9, axis=0)])
    # climate summary per cell
    yrs = days.year.values
    annual = np.stack([rain[yrs == y].sum(0) for y in years])
    jjas = np.isin(days.month.values, [6, 7, 8, 9])
    summ = dict(rain_mm=np.median(annual, 0), rain_min=annual.min(0), rain_max=annual.max(0),
                monsoon_share=rain[jjas].sum(0) / rain.sum(0),
                jan_low=tlow[days.month.values == 1].mean(0), jan_high=thigh[days.month.values == 1].mean(0),
                may_high=thigh[days.month.values == 5].mean(0),
                hot40_days=(thigh >= 40).sum(0) / len(years))
    np.savez_compressed(a.out, lats=lats, lons=lons, crops=crops.crop.values.astype(str), fields=np.array(fields),
                        scores=out, years=np.array([a.start, a.end]),
                        **{"sum_" + k: v.astype(np.float32) for k, v in summ.items()})
    print(f"wrote {a.out} in {time.time()-t0:.0f}s", file=sys.stderr)


if __name__ == "__main__":
    main()
