"""Google Maps link formats FarmRead must read. Run: python farmread/tests/test_maps_links.py"""
import sys; import os; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from location import from_maps_url, is_maps_host
cases = [
 ("https://www.google.com/maps/place/Ames,+IA/@42.0308,-93.6319,13z/data=!3m1!4b1!4m6!3m5!1s0x87ee70!8m2!3d42.0307812!4d-93.6319131", (42.0307812, -93.6319131)),
 ("https://www.google.com/maps/@-12.6012,-55.8034,1500m/data=!3m1!1e3", (-12.6012, -55.8034)),
 ("https://www.google.com/maps?q=48.25,1.70", (48.25, 1.70)),
 ("https://maps.google.com/?q=loc:-31.40+117.60", (-31.40, 117.60)),
 ("https://www.google.com/maps/search/?api=1&query=0.62%2C35.10", (0.62, 35.10)),
 ("https://www.google.com/maps/dir/?api=1&destination=-33.9,-60.6", (-33.9, -60.6)),
 ("https://www.google.fr/maps/place/48%C2%B015'00.0%22N+1%C2%B042'00.0%22E/@48.25,1.7,17z/data=!3m1!1e3!4m4!3m3!8m2!3d48.25!4d1.7", (48.25, 1.7)),
 ("https://www.google.com.br/maps/place/12%C2%B036'00.0%22S+55%C2%B048'00.0%22W/", (-12.6, -55.8)),
 ("https://www.google.com/maps/place/-12.6,-55.8", (-12.6, -55.8)),
 ("https://www.google.co.ke/maps/search/0.62,+35.1/@0.62,35.1,15z", (0.62, 35.1)),
 ("https://consent.google.com/m?continue=https://www.google.com/maps/@36.8,116.3,15z&gl=DE", (36.8, 116.3)),
 ("https://www.google.com.au/maps/place/31%C2%B024'00.0%22S+117%C2%B036'00.0%22E/@-31.4,117.6,17z", (-31.4, 117.6)),
]
bad = 0
for u, want in cases:
    try: got = from_maps_url(u)[0]
    except Exception as e: got = repr(e)
    ok = isinstance(got, tuple) and abs(got[0]-want[0]) < 1e-4 and abs(got[1]-want[1]) < 1e-4
    bad += not ok
    print("ok " if ok else "BAD", got, u[:80])
for h, w in [("www.google.com.br", True), ("google.fr", True), ("maps.google.co.in", True), ("maps.app.goo.gl", True),
             ("www.google.com.evil.io", False), ("evilgoogle.com", False), ("google.com.attacker.net", False)]:
    print("ok " if is_maps_host(h) == w else "BAD", h); bad += is_maps_host(h) != w
sys.exit(bad)
