#!/usr/bin/env python3
"""Build the private report page from an areascan folder and a fieldsat folder.

python3 build_page.py --area village/area --field village/pin --place "My village" --out page/
"""
import argparse, csv, html, json, os, shutil
from PIL import Image


def webp(src, dst, width=None):
    im = Image.open(src).convert("RGB")
    if width and im.width > width:
        im = im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)
    im.save(dst, "WEBP", quality=84, method=6)


def pct(x):
    return f"{round(100 * x)}%"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", required=True)
    ap.add_argument("--field", required=True)
    ap.add_argument("--place", required=True)
    ap.add_argument("--field-label", default="At the exact pin from your Maps link")
    ap.add_argument("--field-note", default="")
    ap.add_argument("--headline")
    ap.add_argument("--zoom", help="plotzoom output folder (plot_zoom.png, vs_village.json)")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    meta = json.load(open(os.path.join(a.area, "area_summary.json")))
    webp(os.path.join(a.area, "area_reference.png"), os.path.join(a.out, "ref.webp"), 1400)
    webp(os.path.join(a.area, "area_seasons.png"), os.path.join(a.out, "seasons.webp"), 1600)
    webp(os.path.join(a.area, "area_farmland.png"), os.path.join(a.out, "farmland.webp"), 900)
    webp(os.path.join(a.field, "ndvi_timeseries.png"), os.path.join(a.out, "series.webp"), 1800)
    webp(os.path.join(a.field, "season_peaks.png"), os.path.join(a.out, "peaks.webp"), 1300)

    zoom_html = ""
    if a.zoom:
        webp(os.path.join(a.zoom, "plot_zoom.png"), os.path.join(a.out, "zoom.webp"), 1800)
        vs = json.load(open(os.path.join(a.zoom, "vs_village.json")))
        vrows = "".join(
            f"<tr><td>{html.escape(v['season'])}</td><td>{v['plot_peak']}</td><td>{v['village_cropped_median'] if v['village_cropped_median'] is not None else ''}</td></tr>"
            for v in vs["seasons"])
        zoom_html = f"""<section>
<h2>Your plot next to its neighbours</h2>
<p class=lead>A 400 m square around your pin. The circle is the part the history uses ({vs['radius_m']:.0f} m radius). The dark patch just north-west of it looks like trees and sits just outside the circle.</p>
<img src=zoom.webp alt="Close-up of your plot each season" width=1800 height=400 loading=lazy>
<div class=two style="margin-top:20px"><div class=scroll><table class=stack><thead><tr><th>Season</th><th>Your plot peak</th><th>Cropped fields around the village, median</th></tr></thead><tbody>{vrows}</tbody></table></div>
<div><p class=small>Peak NDVI near 0.85 in rabi is a thick, healthy canopy. Your plot sits level with the typical cropped field in the village in most seasons.</p></div></div>
</section>"""

    S = {s["season"]: s for s in meta["seasons"]}
    done = [s for s in meta["seasons"] if not s["in_progress"]]

    def avg(kind):
        v = [s["cropped_share_of_farmland"] for s in done if s["season"].startswith(kind)]
        return sum(v) / len(v)

    k, r, z = avg("Kharif"), avg("Rabi"), avg("Zaid")
    figs = [(pct(meta["farmland_share_of_area"]), "of the land around the village is farmland"),
            (pct(k), "of that farmland carries a kharif crop"),
            (pct(r), "carries a rabi crop"),
            (pct(z), "carries anything in zaid (Apr to Jun)")]
    rows = list(csv.DictReader(open(os.path.join(a.field, "seasons.csv"))))
    trows = "".join(
        f"<tr><td>{html.escape(x['season'])}</td><td>{html.escape(x['use'])}</td>"
        f"<td>{html.escape(x['peak_ndvi'] or '')}</td><td>{html.escape(x['peak_date'] or '')}</td>"
        f"<td>{html.escape(x['clear_images'])}</td><td>{html.escape(x.get('vs_usual') or '')}</td></tr>"
        for x in rows if int(x["clear_images"] or 0) > 0)
    area_rows = "".join(
        f"<tr><td>{html.escape(s['season'])}{' (so far)' if s['in_progress'] else ''}</td>"
        f"<td><div class=bar><i style='width:{round(100*s['cropped_share_of_farmland'])}%'></i></div></td>"
        f"<td>{pct(s['cropped_share_of_farmland'])}</td><td>{s['passes']}</td></tr>"
        for s in meta["seasons"])
    fig_html = "".join(f"<div class=fig><b>{v}</b><span>{html.escape(t)}</span></div>" for v, t in figs)
    lat, lon = meta["centre"]
    place = html.escape(a.place)
    page = f"""<!DOCTYPE html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Farm crop history from satellite</title>
<meta name="claude:search" content="A report on farmland around a village in Uttar Pradesh, built from free Sentinel-2 satellite images. It shows season by season crop maps, a lettered grid on a satellite photo for finding one plot, and the crop history at one pin. Similar to a farm monitoring or remote sensing report.">
<link rel=preconnect href=https://fonts.googleapis.com><link rel=preconnect href=https://fonts.gstatic.com crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Archivo:wght@500;800&family=Inter:wght@400;600&display=swap" rel=stylesheet>
<style>
:root{{color-scheme:light dark;--bg:light-dark(#ffffff,#0f1410);--ink:light-dark(#18201a,#e9eee8);--soft:light-dark(#5b665d,#a7b3a9);--band:light-dark(#1f4d2b,#16331d);--bandink:#f3f6ef;--acc:#e3b505;--line:light-dark(#e3e8e2,#27312a);--pan:light-dark(#f4f7f2,#162019)}}
:root[data-theme=light]{{color-scheme:light}}:root[data-theme=dark]{{color-scheme:dark}}
*{{box-sizing:border-box;min-width:0}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 Inter,system-ui,sans-serif;overflow-x:clip}}
h1,h2{{font-family:Archivo,Inter,sans-serif;font-weight:800;line-height:1.05;margin:0 0 12px}}
h1{{font-size:clamp(30px,5vw,48px)}}h2{{font-size:clamp(22px,3vw,30px);margin-top:8px}}
header{{background:var(--band);color:var(--bandink);padding:40px 16px 28px}}
.w{{max-width:1240px;margin:0 auto;padding:0 16px}}
header .w{{padding:0}}
header p{{max-width:68ch;color:#d5e2d3;margin:0 0 20px}}
.figs{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}}
.fig{{background:rgba(255,255,255,.08);border-radius:10px;padding:14px}}
.fig b{{display:block;font:800 40px/1 Archivo,sans-serif;color:var(--acc)}}.fig span{{font-size:14px;color:#d5e2d3}}
section{{padding:36px 0;border-bottom:1px solid var(--line)}}
.lead{{max-width:70ch;color:var(--soft)}}
.two{{display:grid;grid-template-columns:minmax(0,3fr) minmax(0,2fr);gap:28px;align-items:start}}
@media(max-width:860px){{.two{{grid-template-columns:minmax(0,1fr)}}}}
img{{max-width:100%;height:auto;display:block;border-radius:8px;background:#fff}}
.ask{{background:var(--pan);border-left:4px solid var(--acc);padding:14px 16px;border-radius:6px}}
table{{border-collapse:collapse;width:100%;font-size:15px}}th,td{{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line)}}th{{font-weight:600;color:var(--soft)}}
.bar{{background:var(--line);height:12px;border-radius:6px;overflow:hidden;min-width:80px}}.bar i{{display:block;height:100%;background:#3d8b4f}}
ul{{padding-left:20px}}li{{margin:4px 0}}
.small{{font-size:13px;color:var(--soft)}}
pre,.scroll{{overflow-x:auto}}code{{overflow-wrap:anywhere;background:var(--pan);padding:1px 5px;border-radius:4px;font-size:14px}}
@media(max-width:600px){{table{{font-size:13px}}.stack thead{{display:none}}.stack tr{{display:grid;padding-block:10px}}.stack td{{display:flow-root;border:0;padding:3px 0;padding-inline-start:8em;text-align:start}}.stack td::before{{content:attr(data-l);float:inline-start;width:7.5em;margin-inline-start:-8em;white-space:normal}}.stack td:empty{{display:none}}}}
</style><script>new MutationObserver(()=>{{for(const c of document.querySelectorAll('.stack td:not([data-l])')){{let i=0,p=c;while(p=p.previousElementSibling)i+=p.colSpan;c.dataset.l=c.closest('table').rows[0].cells[i]?.textContent||''}}}}).observe(document,{{childList:true,subtree:true}})</script></head><body>
<header><div class=w>
<h1>{html.escape(a.headline) if a.headline else f"Around {place}, fields grow two crops a year and sit mostly empty in summer"}</h1>
<p>Free Sentinel-2 satellite images: every clear pass since 2019 on your plot, and the last two years over 2.4 km by 2.4 km around {place}. No sign-up and no hardware on the ground.{"" if a.zoom else " Your own plot is not marked yet."}</p>
<div class=figs>{fig_html}</div>
</div></header>
<main class=w>
<section>
<h2>{html.escape(a.field_label)}</h2>
<p class=lead>{html.escape(a.field_note)}</p>
<img src=series.webp alt="Green cover at the pin, every clear pass since 2019" width=1800 height=580 loading=lazy>
<div class=two style="margin-top:20px">
<div class=scroll><table class=stack><thead><tr><th>Season</th><th>What the satellite saw</th><th>Peak NDVI</th><th>Peak date</th><th>Clear passes</th><th>vs usual</th></tr></thead><tbody>{trows}</tbody></table></div>
<div><img src=peaks.webp alt="Peak green cover per season" width=1300 height=520 loading=lazy>
<p class=small>NDVI runs from about 0.1 for bare soil to 0.8 or more for a thick healthy crop. "vs usual" compares a season with the same season in other years at the same spot.</p></div>
</div>
</section>
{zoom_html}
<section class=two>
<div><img src=ref.webp alt="Satellite photo of the area around {place} with a lettered grid" width=1400 height=1400></div>
<div>
<h2>{"The fields around " + place if a.zoom else "Find your plot on this grid"}</h2>
<p>Each cell is 250 m across. The red cross is the {place} pin from your Maps link ({lat:.5f}, {lon:.5f}). Photo taken {html.escape(meta['reference_date'])}.</p>
{"" if a.zoom else '<div class=ask>Tell me the cell your plot sits in, such as D5, or better, the corners from Google Maps or the khasra number from UP Bhunaksha. Then I run the full history on that exact plot.</div>'}
<p class=small>At 10 m per pixel a 1.5 acre plot is about 60 pixels, so field edges show but not boundary stones.</p>
</div>
</section>
<section>
<h2>Every season, mapped</h2>
<p class=lead>Peak green cover in each season. Dark green is a full crop canopy, red is bare soil. The village and roads stay pale every season. Summer (zaid) is mostly red: most farmland is left bare from April to June.</p>
<img src=seasons.webp alt="Season by season maps of green cover around {place}" width=1600 height=1600 loading=lazy>
</section>
<section class=two>
<div>
<h2>Share of farmland cropped each season</h2>
<table class=stack><thead><tr><th>Season</th><th></th><th>Cropped</th><th>Clear passes</th></tr></thead><tbody>{area_rows}</tbody></table>
<p class=small>Farmland here means land that reached a full crop canopy and was also bare at some point in the last two years, which leaves out the village, roads and tree groves (untinted on the image beside).</p>
</div>
<div><img src=farmland.webp alt="Farmland tinted on the satellite photo" width=900 height=900 loading=lazy></div>
</section>
<section class=two>
<div>
<h2>What the satellite cannot tell you</h2>
<ul>
<li><b>Soil nutrients and pH:</b> nitrogen, phosphorus, potassium, organic carbon and pH need one lab soil test per plot.</li>
<li><b>Which crop exactly:</b> timing narrows it (a green peak in February, gone by late March, fits wheat), but naming the crop needs a farmer's word or a trained model.</li>
<li><b>Deep soil moisture:</b> the canopy water index sees leaves and the top few centimetres only.</li>
<li><b>Monsoon months:</b> clouds hide most kharif passes, so kharif rows rest on fewer images. Radar (Sentinel-1) sees through cloud, but it is not reachable from where this runs yet.</li>
</ul>
</div>
<div>
<h2>Works for any location</h2>
<p>The tool takes any of these and builds the same report:</p>
<ul>
<li>A Google Maps link, like the one you sent</li>
<li>A pin, such as <code>25.4400, 81.8400</code> or <code>25.4400° N, 81.8400° E</code></li>
<li>Three or more corners of a field</li>
<li>A boundary drawn in Google My Maps or Google Earth (KML)</li>
</ul>
<p class=small>Source: Google Cloud's public copy of ESA Sentinel-2 Level-2A, read anonymously. Clouds masked with the satellite's own scene classification.</p>
</div>
</section>
</main></body></html>"""
    open(os.path.join(a.out, "index.html"), "w").write(page)
    print("wrote", a.out)


if __name__ == "__main__":
    main()
