#!/usr/bin/env python3
"""Rank crops and yearly rotations for one field, remotely.

  python3 suitability.py --climate climate.csv --lat 25.44 --ph 7.5 --clay 24 \
      --crops crops.csv --out ranking/

Each crop in crops.csv is grown, on paper, in every year of the climate record
at its usual sowing date. For each year it gets:
  * temperature fit: share of its days with a daily mean inside its best range,
    minus days hotter than it can stand
  * waterlogging risk: years with a very wet spell (3-day rain over 120 mm)
    while it is in the field, weighted by how badly it takes standing water
  * soil fit: pH and clay inside its range
  * water: crop water use (FAO-56 Kc x Hargreaves ET0) minus useful rain = the
    borewell water it needs
  * money: yield x price + straw/fodder - cost. The "expected" figure counts
    only the share of the price you can rely on (all of it for wheat and paddy,
    90% for other MSP crops, 70% for crops with no MSP) and scales by the fit
Then rotations (kharif + rabi + optional zaid) whose dates don't clash are
ranked by expected money per acre per year.

Yield, price and cost in crops.csv are typical figures for irrigated central
Uttar Pradesh, to be replaced with local ones. ERA5 climate is a 27 km
average: it smooths frost nights and single-day downpours.
"""
import argparse, os, json, math, itertools
import numpy as np, pandas as pd

WATERLOG_W = {"tolerant": 0, "moderate": 15, "sensitive": 35, "very sensitive": 60}
# share of the listed price you can count on: wheat and paddy are bought at MSP
# in UP; pulses and oilseeds often sell a little under it; crops with no MSP swing
MARKET_K = {"low": 1.0, "medium": 0.9, "high": 0.7}


def ra_mm(lat, doy):
    """Extraterrestrial radiation as mm/day of evaporation (FAO-56 eq. 21)."""
    phi = math.radians(lat)
    dr = 1 + 0.033 * np.cos(2 * np.pi * doy / 365)
    d = 0.409 * np.sin(2 * np.pi * doy / 365 - 1.39)
    ws = np.arccos(-np.tan(phi) * np.tan(d))
    ra = 24 * 60 / np.pi * 0.082 * dr * (ws * np.sin(phi) * np.sin(d) + np.cos(phi) * np.cos(d) * np.sin(ws))
    return 0.408 * ra


def load_climate(path, lat):
    c = pd.read_csv(path, parse_dates=["date"], index_col="date").sort_index()
    c[["tlow", "thigh"]] = c[["tlow", "thigh"]].interpolate(limit_direction="both")
    c["tmean"] = (c.tlow + c.thigh) / 2
    # Hargreaves with the high read about 1 C low in ERA5 6-hourly data
    rng = (c.thigh + 1 - c.tlow).clip(lower=0)
    c["et0"] = 0.0023 * ra_mm(lat, c.index.dayofyear.values) * (c.tmean + 0.5 + 17.8) * np.sqrt(rng)
    c["rain_eff"] = np.minimum(c.rain, 25) * 0.8   # rain beyond 25 mm a day runs off
    c["rain3"] = c.rain.rolling(3).sum()
    return c


def kc_curve(n, ini, mid, end):
    x = np.arange(n) / n
    return np.where(x < 0.2, ini, np.where(x < 0.45, ini + (mid - ini) * (x - 0.2) / 0.25,
                    np.where(x < 0.8, mid, mid + (end - mid) * (x - 0.8) / 0.2)))


def season_dates(row, year):
    m, d = map(int, row.sow_mmdd.split("-"))
    s = pd.Timestamp(year=year, month=m, day=d)
    return s, s + pd.Timedelta(days=int(row.days) - 1)


def score_crop(row, clim, ph, clay):
    years = sorted(set(clim.index.year))
    per = []
    kc = kc_curve(int(row.days), row.kc_ini, row.kc_mid, row.kc_end)
    for y in years:
        s, e = season_dates(row, y)
        seg = clim[s:e]
        if len(seg) < row.days * 0.95:
            continue
        k = kc[:len(seg)]
        fit = ((seg.tmean >= row.t_min_opt) & (seg.tmean <= row.t_max_opt)).mean()
        hot = int((seg.thigh > row.t_kill_high).sum())
        cold = int((seg.tlow < 4).sum())
        wet = bool(seg.rain3.max() > 120)
        etc = float((seg.et0.values * k).sum()) + row.extra_water_mm
        irr = max(0.0, etc - float(seg.rain_eff.sum()))
        per.append(dict(year=y, fit=fit, hot=hot, cold=cold, wet=wet, etc=etc, rain=float(seg.rain.sum()), irr=irr))
    p = pd.DataFrame(per)
    temp = 100 * p.fit.median() - 2 * p.hot.mean() - 2 * p.cold.mean()
    wet_frac = p.wet.mean()
    waterlog_pen = WATERLOG_W[row.waterlog] * wet_frac
    soil_pen = (0 if row.ph_min <= ph <= row.ph_max else 30) + (0 if row.clay_min <= clay <= row.clay_max else 25)
    score = float(np.clip(temp - waterlog_pen - soil_pen, 0, 100))
    gross = row.yield_q_acre * row.price_rs_q + row.byproduct_rs_acre
    net = gross - row.cost_rs_acre
    safe_net = row.yield_q_acre * row.price_rs_q * MARKET_K[row.market_risk] + row.byproduct_rs_acre - row.cost_rs_acre
    return dict(crop=row.crop, season=row.season, sow=row.sow_mmdd, days=int(row.days),
                score=round(score), temp_fit=round(100 * p.fit.median()), hot_days=round(p.hot.mean(), 1),
                wet_years=f"{int(p.wet.sum())}/{len(p)}", soil_ok=soil_pen == 0,
                water_use_mm=round(p.etc.median()), rain_in_season_mm=round(p.rain.median()),
                irrigation_mm=round(p.irr.median()), irrigation_mm_dry_year=round(p.irr.quantile(0.9)),
                irrigations=round(p.irr.median() / 60, 1),
                gross_rs_acre=round(gross), net_rs_acre=round(net), expected_net_rs_acre=round(safe_net * score / 100), market_risk=row.market_risk,
                price_basis=row.price_basis, note=row.note if isinstance(row.note, str) else "")


def rotations(r):
    r = r[r.soil_ok]  # a crop the soil doesn't suit is listed but kept out of rotations
    k = r[r.season == "kharif"]; b = r[r.season == "rabi"]; z = r[r.season == "zaid"]
    def span(row):
        m, d = map(int, row.sow.split("-"))
        s = pd.Timestamp(2020, m, d)
        if row.season == "rabi" and m < 7:
            s = pd.Timestamp(2021, m, d)
        if row.season == "zaid":
            s = pd.Timestamp(2021, m, d)
        return s, s + pd.Timedelta(days=row.days - 1)
    out = []
    zopts = [None] + [row for _, row in z.iterrows()]
    for (_, kr), (_, br) in itertools.product(k.iterrows(), b.iterrows()):
        ks, ke = span(kr); bs, be = span(br)
        if ke + pd.Timedelta(days=7) > bs:
            continue
        for zr in zopts:
            if zr is not None:
                zs, ze = span(zr)
                if be + pd.Timedelta(days=5) > zs or ze > ks + pd.Timedelta(days=365):
                    continue
            parts = [kr, br] + ([zr] if zr is not None else [])
            out.append(dict(rotation=" + ".join(p.crop for p in parts),
                            expected_net_rs_acre=sum(p.expected_net_rs_acre for p in parts),
                            net_rs_acre_if_all_goes_well=sum(p.net_rs_acre for p in parts),
                            irrigation_mm=sum(p.irrigation_mm for p in parts),
                            min_score=min(p.score for p in parts),
                            market_risk=max((p.market_risk for p in parts), key=["low", "medium", "high"].index)))
    return pd.DataFrame(out).sort_values("expected_net_rs_acre", ascending=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--climate", required=True)
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--ph", type=float, required=True)
    ap.add_argument("--clay", type=float, required=True, help="clay %% in the top 30 cm")
    ap.add_argument("--crops", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "crops.csv"))
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    clim = load_climate(a.climate, a.lat)
    crops = pd.read_csv(a.crops)
    r = pd.DataFrame([score_crop(row, clim, a.ph, a.clay) for row in crops.itertuples()])
    r = r.sort_values(["season", "expected_net_rs_acre"], ascending=[True, False])
    r.to_csv(os.path.join(a.out, "crops_ranked.csv"), index=False)
    rot = rotations(r)
    rot.to_csv(os.path.join(a.out, "rotations_ranked.csv"), index=False)
    pd.set_option("display.width", 220); pd.set_option("display.max_columns", 30)
    print(r[["crop", "season", "score", "temp_fit", "hot_days", "wet_years", "soil_ok", "irrigation_mm",
             "irrigations", "net_rs_acre", "expected_net_rs_acre"]].to_string(index=False))
    print(rot.head(12).to_string(index=False))


if __name__ == "__main__":
    main()
