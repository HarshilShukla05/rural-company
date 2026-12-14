# rural-company

Two parts: `farm-satellite`, the command-line tools below, and [FarmRead](farmread/README.md), the free public site built on them.

Crop history for any field in India from free Sentinel-2 satellite data. No account, no key, no field hardware.

## What it does

- `fieldsat.py run "<where>" --out dir/` reads every Sentinel-2 pass over one field since 2019 (about every 2 to 5 days), masks clouds with the satellite's own scene classification, and gives:
  - `obs.csv`: one row per pass (NDVI green cover, NDMI canopy water, clear fraction)
  - `seasons.csv`: one row per season (Kharif, Rabi, Zaid): cropped or fallow, peak green cover and its date, and how it compares with the field's own usual
  - `ndvi_timeseries.png`, `season_peaks.png`
- `areascan.py --where "<where>" --radius 1000 --out dir/` maps every field around a pin, season by season, plus a true-colour image with a lettered grid so a person can point at their own plot.

`<where>` can be any of:

| Input | Example |
|---|---|
| pin | `25.4400, 81.8400` |
| Google Maps text | `25.4400° N, 81.8400° E` or `25°26'24.0"N 81°50'24.0"E` |
| Google Maps link | full link or `maps.app.goo.gl/...` short link |
| corners (3+) | `25.440,81.840; 25.440,81.841; 25.441,81.841; 25.441,81.840` |
| file | GeoJSON, or KML/KMZ drawn in Google My Maps or Google Earth |

A single pin is read as a 35 m circle around it (about 1 acre). Corners are better.

## Data source

Google Cloud's public copy of Sentinel-2 Level-2A (surface reflectance), bucket `gcp-public-data-sentinel-2`, read anonymously over HTTPS. Only a small window around the field is downloaded from each scene, about 2 seconds per band. Processing baseline 04.00 and later carries a +1000 offset, which the code removes.

## Limits

- Satellite light cannot measure soil nutrients (N, P, K), pH, organic carbon or moisture below the surface. One lab soil test per field covers that.
- It shows how green and how wet the canopy is, not which crop. Season timing narrows it (a Feb peak that ends in late March is very likely wheat), but naming the crop needs ground truth or a trained classifier.
- Monsoon clouds hide most Kharif passes. Sentinel-1 radar sees through clouds, but it is not in Google's public bucket; it needs another source (Copernicus Data Space or Earth Engine, both with a free account).
- 10 m pixels: a 1.5 acre field is about 60 pixels. Edges mix with neighbours, so the code uses the median of pixels inside the boundary.

## Setup

```
python3 -m pip install numpy pandas matplotlib rasterio shapely pyproj mgrs
```

## What to grow (first version)

1. `climate.py --where "<pin>" --out climate.csv`: 10 years of daily rain and temperature from ERA5 (Google's public ARCO copy, ends 2021).
2. `cropid.py --where "<pin>" --out cropid.csv`: satellite clues to which crop grew (standing water for paddy, yellow flowers for mustard).
3. `suitability.py --climate climate.csv --lat <lat> --ph <pH> --clay <clay %> --out ranking/`: scores every crop in `crops.csv` for temperature, heat, wet spells, soil and borewell water, then ranks yearly rotations by expected money per acre.

Soil pH and clay come from the SoilGrids map (or a soil test). Yields, prices and costs in `crops.csv` are typical figures for irrigated central Uttar Pradesh; replace them with local ones.

## FarmRead: the public site

A free web version of this tool for any field on Earth (history since 2019, seasons read from each field) lives in [`farmread/`](farmread/README.md).
