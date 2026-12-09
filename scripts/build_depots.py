#!/usr/bin/env python3
"""Bus depots from OpenStreetMap, so a charter driver can type "CDC Dural" or "Busways Blacktown" and
pick the depot without knowing its street address.

Usage: python3 scripts/build_depots.py <depots.geojsonseq> <out.json>

The input is `osmium export -f geojsonseq` of the places tagged as depots, bus stations or industrial
sites (the workflow cuts these out of the Australia map first). Kept: places tagged as a bus depot, and
places named "... Depot" that belong to a bus company or say "bus"/"coach". Train and tram depots are
left out.
"""
import json, math, re, sys

BUS_FIRMS = re.compile(r"\b(bus|buses|coach|coaches|cdc|comfortdelgro|busways|transdev|keolis|transit systems|"
                       r"hillsbus|forest coach|interline|punchbowl bus|u-go mobility|state transit|kinetic|skybus|"
                       r"ventura|dysons|cdc victoria|surfside|sunbus|translink|transperth|path transit|swan transit|"
                       r"adelaide metro|torrens transit|southlink|metro tasmania|redline|tassielink|action buses|transport canberra|"
                       r"red bus|premier motor|newcastle transport|busabout)\b", re.I)
NOT_BUS = re.compile(r"\b(trains?|rail|railway|trams?|light rail|metro trains|sydney trains|freight|fuel|oil|gas|"
                     r"army|defence|council works|waste|garbage|fire|ambulance|police|postal|post)\b", re.I)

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
    tagged = (t.get("amenity") == "bus_depot" or t.get("landuse") == "depot" or t.get("building") == "depot"
              or t.get("industrial") in ("depot", "bus_depot") or t.get("depot") == "bus")
    text = f"{name} {who}"
    if t.get("railway") or (NOT_BUS.search(text) and not re.search(r"\bbus", text, re.I)): return False
    if tagged: return bool(BUS_FIRMS.search(text) or re.search(r"\bdepot\b", name, re.I)) or t.get("depot") == "bus"
    return bool(re.search(r"\b(depot|garage)\b", name, re.I) and BUS_FIRMS.search(text))


def main(src, out):
    found = []
    with open(src) as f:
        for line in f:
            line = line.strip().lstrip("\x1e")
            if not line: continue
            try: ft = json.loads(line)
            except ValueError: continue
            t = ft.get("properties") or {}
            if not keep(t) or not ft.get("geometry"): continue
            c = centre(ft["geometry"])
            if not c: continue
            name = t.get("name") or f"{t.get('operator') or t.get('brand')} depot"
            found.append({"n": name, "o": t.get("operator") or t.get("brand") or "",
                          "s": t.get("addr:suburb") or t.get("addr:city") or "",
                          "lat": round(c[0], 6), "lon": round(c[1], 6)})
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
