# FarmRead

Free public site: paste a Google Maps link or drop a pin on any field on Earth and see its
growing history from Sentinel-2 since 2019, season by season. Seasons come from the field's
own green-ups (India keeps kharif, rabi and zaid). In India it also ranks what to grow.
Live at **https://farmread.discomp.cloud** (after deploy).

```
browser ──> Cloudflare Worker (farmread.discomp.cloud)          ──> Cloud Run (us-central1)
            static page, edge cache, rate limits, daily caps      farmread/api: satellite reads,
            worker/                                               seasons, crop ranking
```

## Parts

| Path | What it is |
|---|---|
| `web/` | The page: Leaflet map, live NDVI chart that fills as passes stream in, season grid, crop plans, "Khet Wrapped" share card. No framework, no tracking. |
| `worker/` | Cloudflare Worker: serves `web/`, proxies `/api/*` to Cloud Run with a shared key, caches finished scans for 3 days. |
| `api/engine.py` | Fast scan: one bucket listing per scene, 20 m SCL then 20 m red + NIR (about 0.6 MB a pass), reads one orbit (the one that sees the pin best), every pass for the last 3 years and about one every 10 days before that, back to Oct 2018, in parallel, newest first. |
| `api/seasons.py` | Seasons from the field's own curve: 8-day greenest composites, green-up cycles, cycle peaks grouped on the calendar into this field's seasons (a winter crop split by dormancy is merged), one fixed window per season per year. No repeating cycle: one row per calendar year. India: kharif/rabi/zaid. |
| `api/app.py` | FastAPI on Cloud Run. Streams NDJSON: `field`, `meta`, `pass`…, `seasons`, `advice`, `done`. |
| `build_climate_grid.py` | One-time build of `data/climate_grid.npz` (ERA5 2014-2021, India at 0.25°), so ranking a pin is an array lookup. Rebuild it if `crops.csv` changes (crop order must match). |
| `deploy/deploy.sh` | One command in Google Cloud Shell: Cloud Run API, then the Worker. |

## Abuse limits

1. Edge: max 3 fresh scans a minute per IP, 40 other API calls a minute per IP.
2. Edge: max 10 fresh scans a day per IP and 100 a day for the whole site (set DAILY_CAP when deploying to change it) (Durable Object; IPs are stored hashed and wiped daily).
3. Edge: repeat pins (rounded to ~10 m) are served from cache and count against nothing.
4. Edge + API: land 56°S to 84°N (Sentinel-2's coverage), field up to 25 ha, pin radius 15-150 m, request body under 4 KB.
5. API: refuses requests without the Worker's key; 2 scans at a time per instance, max 2 instances of 1 vCPU; 240 s per scan (a scan cut short returns the newest years and is not cached); its own daily cap.
6. API: only Google Maps links (google.com and every country domain, maps.app.goo.gl) are expanded; redirects are checked to stay on Google.

## Deploy (Google Cloud Shell)

```
git clone https://github.com/HarshilShukla05/rural-company && cd rural-company
bash farmread/deploy/deploy.sh YOUR_GCP_PROJECT_ID
```

It asks for a Cloudflare API token ("Edit Cloudflare Workers" template, zone discomp.cloud).
The token is read without echo and not saved. Only the `khet` host on discomp.cloud is created.

## Local run

```
cd farmread/api && KP_ORIGIN_KEY=dev uvicorn app:app --port 8088
cd farmread/worker && printf 'ORIGIN_URL=http://127.0.0.1:8088\nORIGIN_KEY=dev\n' > .dev.vars && npx wrangler dev
```

## Limits (shown on the site too)

NDVI shows greenness, not crop names; rainy seasons and northern winters are often
cloud-hidden; snow looks are skipped; remote desert may have no pictures; years before
the last three are read at about 10-day steps; 20 m pixels mix with neighbours on small
fields. Crop plans (India only): soil is the user's choice; money uses typical yields
and MSP or typical prices; climate is 2014-2021 on a 25 km grid; crop scores are tuned
for the north Indian plains.

## Tested fields (Dec 2026, history from Oct 2018)

| Place | Seasons found | Reads as |
|---|---|---|
| Iowa and Illinois corn belt | Jun–Oct | cropped 8 of 8 years, summer crop |
| Beauce, France | Mar–Jul | winter wheat every year, autumn cover crops in some |
| Ukraine | May–Aug | summer crop 7 of 8 years |
| North China Plain | Nov–Jun + Jul–Oct | wheat then maize, double crop every year |
| Punjab, India | kharif / rabi / zaid | paddy + wheat every year, zaid bare |
| Uasin Gishu, Kenya | Apr–Nov | one long-rains crop every year |
| Mato Grosso, Brazil | Nov–Jun | soy then maize (one long green season) |
| Pampas, Argentina | Sep–Dec + Dec–Jun | winter crop + summer crop |
| Western Australia wheatbelt | Jun–Oct | winter crop every year |
| Amazon forest | one row a year | green all year |
| Arizona desert | one row a year | bare |
| Thar desert, India | kharif / rabi / zaid | bare |
| Lake Michigan | — | refused: pin is on water |
