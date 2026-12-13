#!/usr/bin/env python3
"""Daily rainfall and temperature history for any point, from ERA5 (ARCO copy
on Google Cloud's public bucket, read anonymously over HTTPS).

  python3 climate.py --where "25.44, 81.84" --start 2012 --end 2021 --out climate.csv

Rain: total_precipitation_24hr ending 00 UTC (= one day, 05:30 to 05:30 IST
in India). Temperature: 2m_temperature at 00 UTC as the daily low and the
higher of 06 and 12 UTC as the daily high. That suits South Asia (early
morning and afternoon); the high reads about 1 C under the true peak.
This copy of ERA5 ends on 31 Dec 2021.
ERA5 is a 0.25 degree (about 27 km) reanalysis: it gives the local climate,
not field-level differences, and it smooths heavy single-day rain.
"""
import argparse, json, sys, urllib.request, concurrent.futures as cf
import numpy as np, pandas as pd, numcodecs

ROOT = "https://storage.googleapis.com/gcp-public-data-arco-era5/ar/1959-2022-6h-1440x721.zarr"


def get(url, tries=4):
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read()
        except Exception:
            if i == tries - 1:
                raise


def zarray(var):
    return json.loads(get(f"{ROOT}/{var}/.zarray"))


def read_chunk(var, idx, meta):
    raw = get(f"{ROOT}/{var}/{'.'.join(map(str, idx))}")
    codec = numcodecs.get_codec(meta["compressor"])
    data = codec.decode(raw)
    return np.frombuffer(data, dtype=meta["dtype"]).reshape(meta["chunks"])


def times():
    meta = zarray("time")
    attrs = json.loads(get(f"{ROOT}/time/.zattrs"))
    n, c = meta["shape"][0], meta["chunks"][0]
    parts = [read_chunk("time", (i,), meta) for i in range((n + c - 1) // c)]
    t = np.concatenate(parts)[:n]
    unit, _, origin = attrs["units"].partition(" since ")
    return pd.to_datetime(origin) + pd.to_timedelta(t, unit=unit[0] if unit != "hours" else "h")


def point_weights(lat, lon):
    la = np.linspace(90, -90, 721)
    lo = np.arange(1440) * 0.25
    lon = lon % 360
    i = int(np.floor((90 - lat) / 0.25)); j = int(np.floor(lon / 0.25))
    fy = (la[i] - lat) / 0.25; fx = (lon - lo[j]) / 0.25
    return [(i, j, (1 - fy) * (1 - fx)), (i + 1, j, fy * (1 - fx)),
            (i, j + 1, (1 - fy) * fx), (i + 1, j + 1, fy * fx)]


def sample(var, tidx, w, meta):
    a = read_chunk(var, (tidx, 0, 0), meta)[0]
    return float(sum(a[i, j] * k for i, j, k in w))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--where", required=True)
    ap.add_argument("--start", type=int, default=2012)
    ap.add_argument("--end", type=int, default=2021)
    ap.add_argument("--temp-every", type=int, default=1, help="read temperature every Nth day")
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    sys.path.insert(0, __import__("os").path.dirname(__file__))
    from location import to_polygon
    geom, desc = to_polygon(a.where)
    c = geom.centroid
    lat, lon = c.y, c.x
    w = point_weights(lat, lon)
    t = times()
    pos = pd.Series(np.arange(len(t)), index=t)
    days = pd.date_range(f"{a.start}-01-01", f"{a.end}-12-31", freq="D")
    jobs = []
    for k, d in enumerate(days):
        end = d + pd.Timedelta(days=1)
        if end in pos.index:
            jobs.append((d, "rain", "total_precipitation_24hr", int(pos[end])))
        if k % a.temp_every == 0:
            for hh, name in ((0, "tlow"), (6, "t06"), (12, "t12")):
                ts = d + pd.Timedelta(hours=hh)
                if ts in pos.index:
                    jobs.append((d, name, "2m_temperature", int(pos[ts])))
    metas = {v: zarray(v) for v in ("total_precipitation_24hr", "2m_temperature")}
    rows = {}
    done = 0
    with cf.ThreadPoolExecutor(a.workers) as ex:
        futs = {ex.submit(sample, v, ti, w, metas[v]): (d, n) for d, n, v, ti in jobs}
        for f in cf.as_completed(futs):
            d, n = futs[f]
            val = f.result()
            val = val * 1000 if n == "rain" else val - 273.15
            rows.setdefault(d, {})[n] = round(val, 2)
            done += 1
            if done % 500 == 0:
                print(f"{done}/{len(jobs)}", file=sys.stderr)
    df = pd.DataFrame.from_dict(rows, orient="index").sort_index()
    if "t06" in df:
        df["thigh"] = df[["t06", "t12"]].max(axis=1)
        df = df.drop(columns=["t06", "t12"])
    df.index.name = "date"
    df.to_csv(a.out)
    print(f"{desc}: {len(df)} days written to {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
