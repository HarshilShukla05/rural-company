"""Growing seasons for any field on Earth, read from the field's own greenness curve.

India keeps its own calendar (kharif, rabi, zaid), because farmers there name seasons that way.
Everywhere else the seasons come from the data:

  1. The clear passes become one value every 8 days (greenest look in each 8 days, which
     drops most leftover cloud and shadow), short gaps are filled, the curve is smoothed.
  2. Each green-up and fall-back with a real rise (prominence) is one crop cycle.
  3. The peak dates of all cycles, across all years, are grouped on the calendar circle.
     A group that repeats in at least two years is one of this field's seasons.
  4. Each season gets a fixed window (its typical start to its typical end), so every
     year is read the same way and a skipped season shows up as fallow, not as missing.

No repeating cycle (desert, forest, orchard, pasture, a field farmed once) falls back to
one window per calendar year.
"""
import datetime as dt
import math
import numpy as np

STEP = 8                    # days per composite
MAX_GAP = 8                 # composites (64 days) of missing looks we bridge
MIN_PEAK = 0.40             # a cycle must get at least this green
MIN_PROM = 0.15             # and rise at least this much above the troughs around it
MIN_SEP = 60                # days between two cycles' peaks
CLUSTER_GAP = 50            # days on the calendar circle that split two seasons
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()

D = dt.date.fromisoformat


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


# ------------------------------------------------------------------ the curve
def series(ok):
    """ok: clear rows sorted by date. Returns (bin start dates, smoothed values with NaN gaps)."""
    t0 = D(ok[0]["date"])
    n = (D(ok[-1]["date"]) - t0).days // STEP + 1
    v = np.full(n, np.nan)
    for r in ok:
        i = (D(r["date"]) - t0).days // STEP
        v[i] = r["ndvi"] if np.isnan(v[i]) else max(v[i], r["ndvi"])
    # a lone dip far below both neighbours is leftover cloud or shadow, not the crop
    idx = np.flatnonzero(~np.isnan(v))
    for a, b, c in zip(idx, idx[1:], idx[2:]):
        if c - a <= 6 and v[b] < min(v[a], v[c]) - 0.2:
            v[b] = np.nan
    # bridge gaps up to MAX_GAP composites
    idx = np.flatnonzero(~np.isnan(v))
    f = v.copy()
    for a, b in zip(idx, idx[1:]):
        if 1 < b - a <= MAX_GAP + 1:
            f[a:b + 1] = np.linspace(v[a], v[b], b - a + 1)
    # [1 2 1] smoothing, NaN-aware
    s = f.copy()
    for i in range(n):
        w = [(f[j], k) for j, k in ((i - 1, 1), (i, 2), (i + 1, 1)) if 0 <= j < n and not np.isnan(f[j])]
        if not np.isnan(f[i]) and w:
            s[i] = sum(a * k for a, k in w) / sum(k for _, k in w)
    dates = [t0 + dt.timedelta(days=STEP * i + STEP // 2) for i in range(n)]
    return dates, s


def cycles(dates, v):
    """Green-up cycles: list of dict(peak, start, end, value, base)."""
    n = len(v)
    cand = []
    for i in range(n):
        if np.isnan(v[i]) or v[i] < MIN_PEAK:
            continue
        nb = v[max(0, i - 3): i + 4]
        if v[i] < np.nanmax(nb):
            continue
        # prominence: lowest point on each side before the curve climbs higher than this peak
        def side(rng):
            lo, at = v[i], i
            for j in rng:
                if np.isnan(v[j]):
                    continue
                if v[j] > v[i]:
                    break
                if v[j] < lo:
                    lo, at = v[j], j
            return lo, at
        lo_l, at_l = side(range(i - 1, max(-1, i - 1 - 150 // STEP * 2), -1))
        lo_r, at_r = side(range(i + 1, min(n, i + 1 + 150 // STEP * 2)))
        prom = v[i] - max(lo_l, lo_r)
        if prom >= MIN_PROM:
            cand.append(dict(i=i, value=float(v[i]), prom=float(prom), l=at_l, r=at_r))
    keep = []
    for c in sorted(cand, key=lambda c: -c["value"]):
        if all(abs(c["i"] - k["i"]) * STEP >= MIN_SEP for k in keep):
            keep.append(c)
    keep.sort(key=lambda c: c["i"])
    out = []
    for k, c in enumerate(keep):
        # bounds: the trough between this peak and its neighbours, at most 150 days away
        lo = keep[k - 1]["i"] if k else max(0, c["i"] - 150 // STEP)
        hi = keep[k + 1]["i"] if k + 1 < len(keep) else min(n - 1, c["i"] + 150 // STEP)
        seg_l, seg_r = v[lo: c["i"] + 1], v[c["i"]: hi + 1]
        a = lo + (int(np.nanargmin(seg_l)) if np.isfinite(seg_l).any() else 0)
        b = c["i"] + (int(np.nanargmin(seg_r)) if np.isfinite(seg_r).any() else 0)
        # the cycle runs from green-up (a quarter of the way up from the trough) to the same point going down
        up = next((j for j in range(a, c["i"] + 1) if v[j] >= v[a] + 0.25 * (c["value"] - v[a])), a)
        dn = next((j for j in range(b, c["i"] - 1, -1) if v[j] >= v[b] + 0.25 * (c["value"] - v[b])), b)
        out.append(dict(peak=dates[c["i"]], start=dates[up], end=dates[dn], value=c["value"],
                        base=float(max(v[a], v[b]))))
    return out


# ------------------------------------------------------------------ seasons on the calendar
def _doy(d):
    return d.timetuple().tm_yday


def _circ_mean(days):
    a = np.array(days) * 2 * math.pi / 365.25
    m = math.atan2(np.sin(a).mean(), np.cos(a).mean())
    return int(round((m % (2 * math.pi)) * 365.25 / (2 * math.pi))) or 365


def _cdist(a, b):
    d = abs(a - b) % 365
    return min(d, 365 - d)


def group(cyc, years_seen, lat=0.0):
    """Groups cycles by peak date on the calendar. Returns season templates sorted by start."""
    if not cyc:
        return []
    order = sorted(cyc, key=lambda c: _doy(c["peak"]))
    doys = [_doy(c["peak"]) for c in order]
    gaps = [(doys[(k + 1) % len(doys)] - doys[k]) % 365 for k in range(len(doys))]
    if len(doys) == 1 or max(gaps) < CLUSTER_GAP:
        groups = [order]
    else:
        cut = [k for k, g in enumerate(gaps) if g >= CLUSTER_GAP]
        groups = []
        for a, b in zip(cut, cut[1:] + [cut[0] + len(order)]):
            groups.append([order[(a + 1 + j) % len(order)] for j in range(b - a)])
    need = max(2, math.ceil(0.3 * years_seen))
    groups = [g for g in groups if len({c["peak"].year for c in g}) >= need]
    groups = sorted(groups, key=len, reverse=True)[:3]
    tpl = []
    for g in groups:
        pk = _circ_mean([_doy(c["peak"]) for c in g])
        rise = int(np.clip(np.median([(c["peak"] - c["start"]).days for c in g]), 30, 150))
        fall = int(np.clip(np.median([(c["end"] - c["peak"]).days for c in g]), 20, 120))
        tpl.append(dict(peak=pk, a=pk - rise, b=pk + fall, n=len(g), years=len({c["peak"].year for c in g}),
                        top=float(np.median([c["value"] for c in g]))))
    return merge_winter(arrange(tpl), lat)


def merge_winter(tpl, lat):
    """A winter crop greens in autumn, rests through the cold months and greens again in spring.
    Away from the tropics, two seasons split only by a short winter gap are that one crop."""
    if abs(lat) < 25 or len(tpl) < 2:
        return tpl
    winter = (12, 1, 2) if lat > 0 else (6, 7, 8)
    for k in range(len(tpl)):
        t = tpl[k]
        u = tpl[k + 1] if k + 1 < len(tpl) else dict(tpl[0], a=tpl[0]["a"] + 365, b=tpl[0]["b"] + 365, peak=tpl[0]["peak"] + 365)
        gap = u["a"] - t["b"]
        mid = (dt.date(2021, 1, 1) + dt.timedelta(days=((t["b"] + u["a"]) // 2 - 1) % 365)).month
        if gap <= 75 and mid in winter and t["top"] < u["top"]:
            merged = dict(u, a=t["a"], n=t["n"] + u["n"], years=max(t["years"], u["years"]))
            rest = [x for j, x in enumerate(tpl) if j not in (k, (k + 1) % len(tpl))]
            if k + 1 >= len(tpl):            # merged across the year end: keep offsets near the others
                merged = dict(merged, a=merged["a"] - 365, b=merged["b"] - 365, peak=merged["peak"] - 365)
            return merge_winter(arrange(rest + [merged]), lat)
    return tpl


def arrange(tpl):
    """Orders season templates into a crop year and makes their windows touch at most.

    The crop year begins with the season after the longest quiet gap on the calendar.
    Afterwards every window satisfies anchor <= a < b < next a (anchor + 365 for the last)."""
    if not tpl:
        return tpl
    tpl = sorted(tpl, key=lambda t: t["a"] % 365)
    if len(tpl) > 1:
        gaps = [((tpl[(k + 1) % len(tpl)]["a"] - t["b"]) % 365) for k, t in enumerate(tpl)]
        k0 = (int(np.argmax(gaps)) + 1) % len(tpl)
        tpl = tpl[k0:] + tpl[:k0]
    anchor = tpl[0]["a"]
    for t in tpl[1:]:
        while t["a"] < anchor:
            t["a"] += 365; t["b"] += 365; t["peak"] += 365
        while t["a"] >= anchor + 365:
            t["a"] -= 365; t["b"] -= 365; t["peak"] -= 365
    for k, t in enumerate(tpl):
        nxt = tpl[k + 1]["a"] if k + 1 < len(tpl) else tpl[0]["a"] + 365
        if t["b"] >= nxt:
            if len(tpl) == 1:
                t["b"] = nxt - 1
            else:
                mid = (t["b"] + nxt) // 2
                t["b"] = mid
                if k + 1 < len(tpl):
                    tpl[k + 1]["a"] = mid + 1
                else:
                    tpl[0]["a"] = mid + 1 - 365
    return tpl


def _span(a, b):
    """Calendar months of a window given as day-of-year offsets (may run past 365 or below 1)."""
    m = lambda x: MONTHS[(dt.date(2021, 1, 1) + dt.timedelta(days=(x - 1) % 365)).month - 1]
    return f"{m(a)}–{m(b)}"


def derived(ok, first, today, lat):
    dates, v = series(ok)
    cyc = cycles(dates, v)
    years_seen = max(1, round((D(ok[-1]["date"]) - D(ok[0]["date"])).days / 365.25))
    tpl = group(cyc, years_seen, lat)
    if not tpl:
        return yearly(ok, first, today, cyc)
    names = [_span(t["a"], t["b"]) for t in tpl]
    if len(set(names)) < len(names):                       # two seasons in the same months: number them
        names = [f"{nm} ({k + 1})" for k, nm in enumerate(names)]
    out = []
    for y in range(first.year - 1, today.year + 1):
        wins = [(dt.date(y, 1, 1) + dt.timedelta(days=t["a"] - 1), dt.date(y, 1, 1) + dt.timedelta(days=t["b"] - 1))
                for t in tpl]
        y0, y1 = wins[0][0].year, max(b for _, b in wins).year
        row = str(y0) if y0 == y1 else f"{y0}-{str(y1)[2:]}"
        for (a, b), t, nm in zip(wins, tpl, names):
            label = f"{nm} {a.year}" if a.year == b.year else f"{nm} {a.year}-{str(b.year)[2:]}"
            out.append(dict(kind=nm, season=label, row=row, a=a, b=b, peak_doy=t["peak"]))
    kinds = names
    return "derived", kinds, out, cyc, tpl


def yearly(ok, first, today, cyc):
    out = [dict(kind="Year", season=str(y), row=str(y), a=dt.date(y, 1, 1), b=dt.date(y, 12, 31))
           for y in range(first.year, today.year + 1)]
    return "yearly", ["Year"], out, cyc, []


def india(first, today):
    out = []
    for y in range(first.year - 1, today.year + 1):
        row = f"{y}-{str(y + 1)[2:]}"
        out.append(dict(kind="Kharif", season=f"Kharif {y}", row=row, a=dt.date(y, 7, 15), b=dt.date(y, 10, 20)))
        out.append(dict(kind="Rabi", season=f"Rabi {y}-{str(y + 1)[2:]}", row=row, a=dt.date(y, 12, 1), b=dt.date(y + 1, 3, 20)))
        out.append(dict(kind="Zaid", season=f"Zaid {y + 1}", row=row, a=dt.date(y + 1, 4, 15), b=dt.date(y + 1, 6, 15)))
    return "india", ["Kharif", "Rabi", "Zaid"], out


# ------------------------------------------------------------------ read each window
def read(rows, lat, india_names, today=None):
    """Returns dict(scheme, kinds, seasons, cycles) for the field's clear passes."""
    ok = sorted([r for r in rows if r.get("status") == "ok"], key=lambda r: r["date"])
    if not ok:
        return dict(scheme="none", kinds=[], seasons=[], cycles=[])
    first, today = D(ok[0]["date"]), today or dt.date.today()
    if len(ok) < 6:
        scheme, kinds, wins = india(first, today) if india_names else yearly(ok, first, today, [])[:3]
        cyc = []
    elif india_names:
        scheme, kinds, wins = india(first, today)
        cyc = cycles(*series(ok))
    else:
        scheme, kinds, wins, cyc, _ = derived(ok, first, today, lat)
    out = []
    for w in wins:
        a, b = w["a"], w["b"]
        if a < first - dt.timedelta(days=5) or a > today:
            continue
        s = [r for r in ok if a <= D(r["date"]) <= b]
        pre = [r for r in ok if a - dt.timedelta(days=60) <= D(r["date"]) < a + dt.timedelta(days=20)]
        n = len(s)
        vals = np.array([r["ndvi"] for r in s]) if n else np.array([])
        peak = float(np.quantile(vals, 0.9)) if n >= 3 else (float(vals.max()) if n else None)
        pk = max(s, key=lambda r: r["ndvi"])["date"] if n else None
        base = min(r["ndvi"] for r in pre) if pre else (float(vals.min()) if n else 0.0)
        use = classify(peak if n else 0, base, n)
        if scheme == "yearly" and n >= 6 and float(np.quantile(vals, 0.15)) >= 0.5:
            use = "green all year"
        if b > today:
            use = "season under way"
        out.append(dict(kind=w["kind"], season=w["season"], row=w["row"], start=a.isoformat(), end=b.isoformat(),
                        clear=n, peak=round(peak, 2) if peak is not None else None, peak_date=pk, use=use))
    return dict(scheme=scheme, kinds=kinds, seasons=out,
                cycles=[dict(peak=c["peak"].isoformat(), start=c["start"].isoformat(), end=c["end"].isoformat(),
                             value=round(c["value"], 2)) for c in cyc])


# ------------------------------------------------------------------ timing clues
def clues_india(sea):
    notes = {}
    rabi = [s for s in sea if s["kind"] == "Rabi" and s["use"].startswith("cropped") and s["peak_date"]]
    if rabi:
        months = [int(s["peak_date"][5:7]) for s in rabi]
        late = sum(m in (2, 3) for m in months)
        early = sum(m in (12, 1) for m in months)
        notes["Rabi"] = ("Peaks in Feb and stays green into March: wheat-like timing" if late >= early else
                         "Peaks Dec-Jan and is done early: mustard, gram or a short winter crop")
    kh = [s for s in sea if s["kind"] == "Kharif" and s["use"].startswith("cropped") and s["peak_date"]]
    if kh:
        months = [int(s["peak_date"][5:7]) for s in kh]
        notes["Kharif"] = ("Green until October: a long monsoon crop like paddy or arhar"
                           if sum(m >= 10 for m in months) > len(months) / 2 else
                           "Peaks Aug-Sep: a monsoon crop (paddy, maize, bajra or pulses; timing alone can't tell which)")
    z = [s for s in sea if s["kind"] == "Zaid"]
    if z:
        crop = sum(s["use"].startswith("cropped") for s in z)
        notes["Zaid"] = (f"Summer crop in {crop} of {len(z)} years" if crop else
                         "Left bare every summer: room for a 65-day summer moong")
    return notes


def clues_global(res, lat):
    """Plain timing clues per season. Timing alone never names the crop for sure."""
    sea, notes = res["seasons"], {}
    south = lat < 0
    for k in res["kinds"]:
        cropped = [s for s in sea if s["kind"] == k and s["use"].startswith("cropped") and s["peak_date"]]
        done = [s for s in sea if s["kind"] == k and s["use"] != "season under way" and s["clear"]]
        if k == "Year":
            green = sum(s["use"] == "green all year" for s in done)
            if green and green >= len(done) / 2:
                notes[k] = "Green almost all year, every year: pasture, orchard, a perennial crop or trees"
            elif not cropped:
                notes[k] = "No repeating crop cycle: bare, built-up, grazed or farmed only now and then"
            continue
        if not done:
            continue
        months = [int(s["peak_date"][5:7]) for s in cropped]
        if not months:
            notes[k] = f"Not cropped in any of {len(done)} years seen"
            continue
        m = int(np.median(months))
        txt = f"Cropped in {len(cropped)} of {len(done)} years, greenest around {MONTHS[m - 1]}"
        hint = None
        if lat >= 28:
            hint = ("winter-cereal timing (wheat, barley or rapeseed sown the autumn before)" if m in (4, 5, 6) else
                    "summer-crop timing (maize, soybean, sunflower or cotton)" if m in (7, 8, 9) else None)
        elif lat <= -28:
            hint = ("winter-crop timing (wheat, barley or canola)" if m in (7, 8, 9, 10) else
                    "summer-crop timing (soybean, maize, sorghum or cotton)" if m in (12, 1, 2, 3) else None)
        span = [(D(s["end"]) - D(s["start"])).days for s in done]
        if span and np.median(span) >= 200 and abs(lat) < 28:
            hint = (hint + "; " if hint else "") + "green for most of the year: two crops back to back, or one long crop"
        if hint:
            txt += f": {hint}"
        notes[k] = txt
    if len([k for k in res["kinds"] if k != "Year"]) >= 2:
        rows = {}
        for x in sea:
            if x["use"] != "season under way":
                rows.setdefault(x["row"], []).append(x["use"].startswith("cropped"))
        full = [r for r in rows.values() if len(r) == len(res["kinds"])]
        two = sum(sum(r) >= 2 for r in full)
        if two:
            notes["Double crop"] = f"Two or more crops in the same crop year in {two} of {len(full)} years"
    else:
        per_year = {}
        for c in res["cycles"]:
            per_year[c["peak"][:4]] = per_year.get(c["peak"][:4], 0) + 1
        two = sum(n >= 2 for n in per_year.values())
        if two >= 2:
            notes["Double crop"] = f"Two green-ups in one year (a second crop or a cover crop) in {two} of {len(per_year)} years"
    return notes
