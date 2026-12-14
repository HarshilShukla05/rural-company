"""Turn whatever location a person gives into a field polygon (WGS84 lon/lat).

Accepted:
  25.4400, 81.8400                      decimal pin
  25.4400° N, 81.8400° E                Google Maps style with hemispheres
  25°26'24.0"N 81°50'24.0"E             degrees-minutes-seconds
  https://www.google.com/maps/...@25.44,81.84,17z   Google Maps link (place, pin or view)
  https://maps.app.goo.gl/xxxx          short link (followed to the full link)
  25.440,81.840; 25.440,81.841; 25.441,81.841; 25.441,81.840   field corners (3 or more)
  field.geojson / field.kml / field.kmz  boundary drawn in Google My Maps or Earth
A single pin becomes a circle of `pin_radius_m` around it.
"""
import json, os, re, urllib.parse, urllib.request, warnings, zipfile
warnings.filterwarnings("ignore", category=DeprecationWarning)

NUM = r"-?\d+(?:\.\d+)?"


def _dms(deg, mins, secs, hemi):
    v = float(deg) + float(mins or 0) / 60 + float(secs or 0) / 3600
    return -v if hemi and hemi.upper() in "SW" else v


def parse_points(text):
    """Return list of (lat, lon) found in free text."""
    t = text.strip()
    # DMS: 25°26'24.0"N 81°50'24.0"E
    dms = re.findall(r"(\d+)\s*°\s*(\d+)\s*['′]\s*(\d+(?:\.\d+)?)?\s*(?:\"|″|'')?\s*([NSEW])", t, re.I)
    if len(dms) >= 2 and len(dms) % 2 == 0:
        vals = [(_dms(d, m, s, h), h.upper()) for d, m, s, h in dms]
        pts = []
        for (a, ha), (b, hb) in zip(vals[::2], vals[1::2]):
            pts.append((a, b) if ha in "NS" else (b, a))
        return pts
    # Decimal with hemispheres: 25.4400° N, 81.8400° E
    hem = re.findall(rf"({NUM})\s*°?\s*([NSEW])\b", t, re.I)
    if len(hem) >= 2 and len(hem) % 2 == 0:
        pts = []
        for (a, ha), (b, hb) in zip(hem[::2], hem[1::2]):
            a = -float(a) if ha.upper() in "SW" else float(a)
            b = -float(b) if hb.upper() in "SW" else float(b)
            pts.append((a, b) if ha.upper() in "NS" else (b, a))
        return pts
    # Plain decimal pairs: "lat,lon" or "lat lon", separated by ; or newlines
    pts = []
    for chunk in re.split(r"[;\n|]+", t):
        nums = re.findall(NUM, chunk)
        for i in range(0, len(nums) - 1, 2):
            pts.append((float(nums[i]), float(nums[i + 1])))
    return pts


MAPS_HOST = re.compile(r"^(?:(?:www|maps)\.)?google\.(?:com|[a-z]{2}|co\.[a-z]{2}|com\.[a-z]{2})$", re.I)
SHORT_HOSTS = {"maps.app.goo.gl", "goo.gl"}


def is_maps_host(host):
    """Google Maps lives on google.com and every country domain (google.fr, google.com.br, google.co.ke...)."""
    host = (host or "").lower().rstrip(".")
    return host in SHORT_HOSTS or bool(MAPS_HOST.match(host))


def from_maps_url(url):
    """Coordinates from a Google Maps URL. Prefers the dropped pin / place over the view centre.

    Handles place and pin links (!3d..!4d..), ?q= / ?query= / ?ll= / ?destination= (also "loc:"),
    /place/<coordinates> in decimal or degrees-minutes-seconds, /search/, /dir/ and the @ view centre,
    on any Google country domain. EU consent pages keep the real link in ?continue=.
    """
    if re.match(r"https?://(maps\.app\.goo\.gl|goo\.gl/maps)/", url):
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": "fieldsat/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            url = r.geturl()
    p = urllib.parse.urlparse(url)
    if (p.hostname or "").startswith("consent.google."):
        cont = urllib.parse.parse_qs(p.query).get("continue")
        if cont:
            url = cont[0]
    u = urllib.parse.unquote_plus(urllib.parse.unquote(url))
    m = re.findall(rf"!3d({NUM})!4d({NUM})", u)  # place / pin marker
    if m:
        return [(float(m[-1][0]), float(m[-1][1]))]
    m = re.search(rf"[?&](?:q|query|ll|center|destination|daddr)=(?:loc:)?\s*({NUM})\s*[,+ ]\s*({NUM})", u)
    if m:
        return [(float(m.group(1)), float(m.group(2)))]
    m = re.search(rf"/(?:place|search|dir)/(?:[^/@]*/)*?\+?({NUM}),\s*\+?({NUM})(?:[/@?]|$)", u)
    if m:
        return [(float(m.group(1)), float(m.group(2)))]
    m = re.search(r"/(?:place|search)/([^/@?]+)", u)   # 25°26'24.0"N 81°50'24.0"E or 25.44° N, 81.84° E
    if m:
        pts = parse_points(m.group(1))
        if len(pts) == 1 and re.search(r"[°NSEW]", m.group(1)):
            return pts
    m = re.search(rf"@({NUM}),({NUM})", u)  # map view centre (last resort)
    if m:
        return [(float(m.group(1)), float(m.group(2)))]
    raise ValueError("no coordinates found in that Maps link")


def from_kml(path):
    data = open(path, "rb").read()
    if path.lower().endswith(".kmz"):
        z = zipfile.ZipFile(path)
        data = z.read([n for n in z.namelist() if n.lower().endswith(".kml")][0])
    txt = data.decode("utf-8", "ignore")
    m = re.search(r"<Polygon>.*?<coordinates>(.*?)</coordinates>", txt, re.S) or \
        re.search(r"<coordinates>(.*?)</coordinates>", txt, re.S)
    if not m:
        raise ValueError("no coordinates in KML")
    pts = []
    for tok in m.group(1).split():
        lon, lat = tok.split(",")[:2]
        pts.append((float(lat), float(lon)))
    return pts


def pin_circle(lat, lon, r):
    from pyproj import Transformer
    from shapely.geometry import Point
    from shapely.ops import transform as T
    back = Transformer.from_crs(f"+proj=aeqd +lat_0={lat} +lon_0={lon} +units=m", 4326, always_xy=True).transform
    return T(back, Point(0, 0).buffer(r, 32))


def to_polygon(spec, pin_radius_m=35.0):
    """Returns (shapely geometry, description)."""
    from shapely.geometry import Polygon, shape
    spec = spec.strip()
    if os.path.exists(spec):
        low = spec.lower()
        if low.endswith((".kml", ".kmz")):
            pts = from_kml(spec)
        else:
            g = json.load(open(spec))
            if g.get("type") == "FeatureCollection":
                g = g["features"][0]
            if g.get("type") == "Feature":
                g = g["geometry"]
            if g["type"] == "Point":
                lon, lat = g["coordinates"][:2]
                return pin_circle(lat, lon, pin_radius_m), f"pin {lat:.5f},{lon:.5f} (circle r={pin_radius_m:.0f} m)"
            return shape(g), "boundary from file"
    elif spec.startswith("http"):
        pts = from_maps_url(spec)
    else:
        pts = parse_points(spec)
    if not pts:
        raise ValueError(f"could not read a location from: {spec!r}")
    for lat, lon in pts:
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError(f"bad coordinate {lat},{lon}")
    if len(pts) == 1:
        lat, lon = pts[0]
        return pin_circle(lat, lon, pin_radius_m), f"pin {lat:.5f},{lon:.5f} (circle r={pin_radius_m:.0f} m)"
    if len(pts) == 2:
        raise ValueError("two points is not a field: give one pin or at least 3 corners")
    poly = Polygon([(lon, lat) for lat, lon in pts])
    if not poly.is_valid:
        poly = poly.convex_hull  # corners given out of order
    return poly, f"boundary from {len(pts)} corners"


if __name__ == "__main__":
    import sys
    g, d = to_polygon(" ".join(sys.argv[1:]))
    print(d, g.centroid.y, g.centroid.x)
