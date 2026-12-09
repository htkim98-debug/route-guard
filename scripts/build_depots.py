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
    print(f"{len(out_list)} bus depots")
    for d in out_list:
        if -34.2 < d["lat"] < -33.4 and 150.5 < d["lon"] < 151.4:     # Sydney, to check in the build log
            print(f"  {d['n']} | {d['o']} | {d['s']} | {d['lat']},{d['lon']}")


if __name__ == "__main__":
    main(*sys.argv[1:])
