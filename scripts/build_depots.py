#!/usr/bin/env python3
"""Bus depots from OpenStreetMap, so a charter driver can type "CDC Dural" or "Busways Blacktown" and
pick the depot without knowing its street address.

Usage: python3 scripts/build_depots.py <depots.geojsonseq> <out.json>

The input is `osmium export -f geojsonseq` of the places tagged as depots, bus stations or industrial
sites (the workflow cuts these out of the Australia map first). Kept: places tagged as a bus depot, and
places named "... Depot" that belong to a bus company or say "bus"/"coach". Train and tram depots are
left out.
"""
import json, math, os, re, sys, time, urllib.parse, urllib.request

BUS_FIRMS = re.compile(r"\b(bus|buses|coach|coaches|cdc|comfortdelgro|busways|transdev|keolis|transit systems|"
                       r"hillsbus|forest coach|interline|punchbowl bus|u-go mobility|state transit|kinetic|skybus|"
                       r"ventura|dysons|cdc victoria|surfside|sunbus|translink|transperth|path transit|swan transit|"
                       r"adelaide metro|torrens transit|southlink|metro tasmania|redline|tassielink|action buses|transport canberra|"
                       r"red bus|premier motor|newcastle transport|busabout|buslines?|bus lines|buslink|coachlines|transit)\b", re.I)
# a bus company's own name (not just "bus"): a site carrying one is that company's depot, office or yard
FIRM = re.compile(r"\b(cdc|comfortdelgro|hillsbus|busways|transdev|keolis|transit systems|forest coach|interline|"
                  r"punchbowl bus|u-go|state transit|kinetic|skybus|ventura|dysons|surfside|sunbus|path transit|"
                  r"swan transit|torrens transit|southlink|metro tasmania|redline|tassielink|action buses|"
                  r"transport canberra|red bus|premier motor|newcastle transport|busabout|bus depot|bus garage|"
                  r"coach depot|buslines?|bus lines|coachlines|transit australia)\b", re.I)
# names shared with other businesses (CDC data centres and distribution centres, Surfside dentists,
# Ventura apartments, Kinetic IT): only a bus depot when the place also says bus, coach or depot
STRONG = re.compile(r"\b(hillsbus|busways|transdev|keolis|transit systems|forest coach|punchbowl bus|u-go|"
                    r"state transit|dysons?|path transit|swan transit|torrens transit|southlink|metro tasmania|"
                    r"tassielink|action buses|transport canberra|busabout|buslines?|bus lines|coachlines|"
                    r"bus depot|bus garage|coach depot|cdc (nsw|victoria|vic|melbourne|geelong|ballarat)|"
                    r"ventura (bus|group)|kinetic|sunbus|red bus|skybus)\b", re.I)
BUSWORD = re.compile(r"\b(bus|buses|coach|coaches|busline)\b", re.I)
NOT_BUS = re.compile(r"\b(kinetic it|data ?cent(re|er)s?|datacentre|campus|distribution|apartments?|residences|markets?|"
                     r"museum|dental|school|pre school|tennis|club|clubrooms|reserve|arcade|substation|trains?|rail|railway|trams?|light rail|metro trains|sydney trains|freight|fuel|oil|gas|"
                     r"army|defence|council|shire|city of|government|works|waste|garbage|fire|ambulance|police|postal|post|"
                     r"nbn|energy|energex|powercor|power|water|seqwater|parks|wildlife|supply|track|boat|europcar|roadtek|"
                     r"maintenance|defunct|former)\b", re.I)

# the app's cities, to list the depots found near each in the build log (kept in step with CITIES in index.html)
CITIES = [
    ('Sydney', -33.8688, 151.2093),
    ('Newcastle', -32.9283, 151.7817),
    ('Central Coast', -33.4269, 151.3417),
    ('Wollongong', -34.4278, 150.8931),
    ('Melbourne', -37.8136, 144.9631),
    ('Geelong', -38.1499, 144.3617),
    ('Ballarat', -37.5622, 143.8503),
    ('Bendigo', -36.7570, 144.2794),
    ('Brisbane', -27.4698, 153.0251),
    ('Gold Coast', -28.0167, 153.4000),
    ('Sunshine Coast', -26.6500, 153.0667),
    ('Toowoomba', -27.5606, 151.9539),
    ('Cairns', -16.9186, 145.7781),
    ('Townsville', -19.2590, 146.8169),
    ('Adelaide', -34.9285, 138.6007),
    ('Murray Bridge', -35.1197, 139.2734),
    ('Victor Harbor', -35.5523, 138.6216),
    ('Mount Gambier', -37.8284, 140.7807),
    ('Whyalla', -33.0327, 137.5648),
    ('Port Augusta', -32.4936, 137.7743),
    ('Port Pirie', -33.1858, 138.0169),
    ('Port Lincoln', -34.7212, 135.8580),
    ('Perth', -31.9505, 115.8605),
    ('Mandurah', -32.5269, 115.7217),
    ('Bunbury', -33.3271, 115.6414),
    ('Busselton', -33.6528, 115.3455),
    ('Albany', -35.0228, 117.8814),
    ('Geraldton', -28.7774, 114.6148),
    ('Kalgoorlie', -30.7489, 121.4658),
    ('Canberra', -35.2809, 149.1300),
    ('Hobart', -42.8821, 147.3272),
    ('Launceston', -41.4332, 147.1441),
    ('Burnie', -41.0526, 145.9061),
    ('Darwin', -12.4634, 130.8456),
    ('Alice Springs', -23.6980, 133.8807),
]


def centre(geom):
    pts = []
    def walk(c):
        if isinstance(c[0], (int, float)): pts.append(c)
        else:
            for x in c: walk(x)
    walk(geom["coordinates"])
    if not pts: return None
    return sum(p[1] for p in pts) / len(pts), sum(p[0] for p in pts) / len(pts)


def keep(t):
    name = t.get("name") or ""
    who = " ".join(t.get(k, "") for k in ("operator", "brand", "owner"))
    if not name and not who: return False
    text = f"{name} {who}"
    # not a bus depot: a council, power, water, phone or train depot, or one the map says has closed
    if t.get("railway") or NOT_BUS.search(text): return False
    # tagged as a bus depot outright, or named for buses or a bus company: kept; a depot or industrial
    # site with no sign of buses (most council and utility depots): left out
    if t.get("amenity") == "bus_depot" or t.get("depot") == "bus": return True
    tagged = t.get("landuse") == "depot" or t.get("building") == "depot" or t.get("industrial") in ("depot", "bus_depot")
    if tagged: return bool(BUS_FIRMS.search(text))
    bussy = STRONG.search(text) or BUSWORD.search(text)
    if re.search(r"\b(depot|garage|layover|stabling|yard)\b", name, re.I) and BUS_FIRMS.search(text) \
            and (bussy or not FIRM.search(text)): return True
    # a car park, building or site of a bus company (many depots are mapped only as that)
    site = (t.get("amenity") in ("parking", "bus_depot") or t.get("landuse") or t.get("building") or t.get("industrial")
            or t.get("depot") or t.get("office"))
    if t.get("power") or t.get("telecom") or t.get("shop"): return False
    return bool(site and FIRM.search(text) and bussy and not t.get("highway") and not t.get("public_transport"))


ROAD = {"road": "rd", "street": "st", "place": "pl", "avenue": "ave", "drive": "dr", "highway": "hwy", "parade": "pde",
        "crescent": "cres", "lane": "ln", "close": "cl", "court": "ct", "way": "way", "terrace": "tce"}


def road_key(name):
    w = re.sub(r"[^a-z0-9 ]", "", (name or "").lower()).split()
    return " ".join(ROAD.get(x, x) for x in w)


def fetch_json(url, tries=4):
    req = urllib.request.Request(url, headers={"User-Agent": "route-guard-depot-build"})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r: return json.load(r)
        except Exception as e:                    # noqa: BLE001
            if attempt == tries - 1: raise
            time.sleep(10 * (attempt + 1))


def points_in(o):
    """(lat, lon) pairs anywhere in a JSON answer (the NSW service's field names are not relied on)."""
    if isinstance(o, dict):
        ks = {k.lower(): v for k, v in o.items()}
        for a, b in (("latitude", "longitude"), ("lat", "lon"), ("lat", "lng"), ("centrey", "centrex"), ("y", "x")):
            if a in ks and b in ks:
                try:
                    la, lo = float(ks[a]), float(ks[b])
                    if -44 < la < -9 and 112 < lo < 154: yield la, lo
                except (TypeError, ValueError): pass
        for v in o.values(): yield from points_in(v)
    elif isinstance(o, list):
        for v in o: yield from points_in(v)


def nsw_address(d):
    """NSW addresses: the NSW Government's address service (Spatial Services), from the official address list."""
    words = d["street"].upper().split()
    url = "https://maps.six.nsw.gov.au/services/public/Address_Location?" + urllib.parse.urlencode({
        "houseNumber": d["no"], "roadName": " ".join(words[:-1]), "roadType": words[-1],
        "suburb": d["s"].upper(), "postCode": d["pc"], "projection": "EPSG:4326"})
    try: res = fetch_json(url)
    except Exception as e:                        # noqa: BLE001
        print(f"EXTRA {d['n']}: NSW address service failed ({e})"); return None
    pts = list(points_in(res))
    print(f"EXTRA {d['n']}: NSW address service gave {json.dumps(res)[:300]}")
    return (round(pts[0][0], 6), round(pts[0][1], 6)) if pts else None


def find_address(d):
    """Where a depot's street address is, from the map's own address search (Photon, the one the app's place
    search uses). Taken only if the house number, street and postcode found are the ones asked for."""
    q = f"{d['no']} {d['street']}, {d['s']} {d['pc']}, Australia"
    url = "https://photon.komoot.io/api/?" + urllib.parse.urlencode({"q": q, "limit": 5, "lang": "en"})
    try: res = fetch_json(url)
    except Exception as e:                        # noqa: BLE001
        print(f"EXTRA {d['n']}: address search failed ({e})"); res = {}
    street = None                                 # where the street itself is, to check the NSW answer against
    for f in res.get("features", []):
        p = f.get("properties", {})
        hn = re.match(r"\d+", p.get("housenumber", "") or "")
        if (hn and hn.group() == d["no"] and road_key(p.get("street")) == road_key(d["street"])
                and p.get("postcode", d["pc"]) == d["pc"]):
            lon, lat = f["geometry"]["coordinates"]
            return round(lat, 6), round(lon, 6)
        if street is None and road_key(p.get("street") or p.get("name")) == road_key(d["street"]) and p.get("postcode", d["pc"]) == d["pc"]:
            lon, lat = f["geometry"]["coordinates"]; street = (lat, lon)
    if d["pc"].startswith("2"):
        ll = nsw_address(d)
        if ll:
            km = math.hypot(ll[0] - street[0], (ll[1] - street[1]) * math.cos(math.radians(ll[0]))) * 111 if street else None
            if km is None or km < 3:              # the street the map knows is near by (or the map doesn't know it)
                print(f"EXTRA {d['n']}: placed by the NSW address service" + (f", {km:.1f} km from the street on the map" if km is not None else ""))
                return ll
            print(f"EXTRA {d['n']}: NSW address service point is {km:.1f} km from {d['street']} on the map, not used")
    got = [f"{x['properties'].get('housenumber','')} {x['properties'].get('street','')} {x['properties'].get('postcode','')}"
           for x in res.get("features", [])[:3]]
    print(f"EXTRA {d['n']}: address not found exactly ({q}); search gave {got}")
    return None


def add_extra(found):
    """Depots the map has no trace of, from the bus companies' own published addresses (scripts/depots_extra.json).
    One already on the map within about 400 m is left as the map has it."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "depots_extra.json")
    if not os.path.exists(path): return
    extra = json.load(open(path))
    gone = [d["closed"] for d in extra if "closed" in d]
    for x in [x for x in found if any(g in f"{x['n']} {x['s']}".lower() for g in gone) and FIRM.search(f"{x['n']} {x['o']}")]:
        found.remove(x); print(f"EXTRA {x['n']}: closed, left out")
    for d in extra:
        if "closed" in d or "no" not in d: continue
        ll = find_address(d)
        if not ll: continue
        near = [x for x in found if abs(x["lat"] - ll[0]) < 0.004 and abs(x["lon"] - ll[1]) < 0.005]
        if near:                                  # on the map already: kept, with the company's name added for search
            x = near[0]
            if d["o"].lower() not in f"{x['n']} {x['o']}".lower(): x["o"] = f"{x['o']}, {d['o']}" if x["o"] else d["o"]
            x["s"] = x["s"] or d["s"]
            print(f"EXTRA {d['n']}: on the map already as {x['n']} ({x['o']}, {x['s']})"); continue
        found.append({"n": d["n"], "o": d["o"], "s": d["s"], "lat": ll[0], "lon": ll[1]})
        print(f"EXTRA {d['n']}: added at {ll[0]},{ll[1]} ({d['no']} {d['street']}, {d['s']})")
    # The gate a bus drives in at, where drivers have told us (depots_extra.json "entry": [lat, lon, heading]).
    # A charter is routed to it, heading in, instead of to the middle of the depot: the road nearest the
    # middle can be an exit-only gate (CDC Dural: the way in is off New Line Road, after the roundabout).
    for d in extra:
        e = d.get("entry")
        if not e: continue
        near = [x for x in found if abs(x["lat"] - e[0]) < 0.004 and abs(x["lon"] - e[1]) < 0.005]
        for x in near: x["e"] = [round(e[0], 6), round(e[1], 6), int(e[2])]
        print(f"ENTRY {d['n']}: way in at {e[0]},{e[1]} heading {e[2]} for {[x['n'] for x in near] or 'no depot found'}")


def main(src, out):
    if src == "--extra-only":                     # just the published-address depots, to check the address search
        found = []; add_extra(found); print(json.dumps(found, indent=1)); return
    found = []
    with open(src) as f:
        for line in f:
            line = line.strip().lstrip("\x1e")
            if not line: continue
            try: ft = json.loads(line)
            except ValueError: continue
            t = ft.get("properties") or {}
            if not ft.get("geometry"): continue
            if not keep(t):
                text = " ".join(t.get(k, "") for k in ("name", "operator", "brand", "owner"))
                if FIRM.search(text):                # named for a bus company but left out: listed, to check
                    c = centre(ft["geometry"])
                    tags = ",".join(f"{k}={v}" for k, v in t.items() if not k.startswith(("addr:", "@")))[:200]
                    if c: print(f"SKIP {c[0]:.5f},{c[1]:.5f} {tags}")
                continue
            c = centre(ft["geometry"])
            if not c: continue
            who = t.get("operator") or t.get("brand")
            name = t.get("name") or (f"{who} depot" if who else "")
            if not name: continue
            found.append({"n": name, "o": t.get("operator") or t.get("brand") or "",
                          "s": t.get("addr:suburb") or t.get("addr:city") or "",
                          "lat": round(c[0], 6), "lon": round(c[1], 6)})
    add_extra(found)
    found.sort(key=lambda d: (d["n"].lower(), d["lat"]))
    out_list = []
    for d in found:                              # one per depot: the same name within 400 m is one place
        if any(x["n"].lower() == d["n"].lower() and abs(x["lat"] - d["lat"]) < 0.004
               and abs(x["lon"] - d["lon"]) < 0.005 for x in out_list): continue
        out_list.append(d)
    with open(out, "w") as f: json.dump(out_list, f, separators=(",", ":"))
    print(f"{len(out_list)} bus depots in Australia")
    near = {c[0]: [] for c in CITIES}
    for d in out_list:                           # each depot under the nearest city, if within about 70 km
        km, c = min((math.hypot(d["lat"] - la, (d["lon"] - lo) * math.cos(math.radians(la))) * 111, n) for n, la, lo in CITIES)
        if km <= 70: near[c].append(d)
    for c, ds in near.items():
        print(f"DEPOTS {c}: {len(ds)}")
        for d in ds: print(f"  {d['n']} | {d['o']} | {d['s']} | {d['lat']},{d['lon']}")


if __name__ == "__main__":
    main(*sys.argv[1:])
