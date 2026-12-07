#!/usr/bin/env python3
"""Build per-route JSON files from a state's bus GTFS feed (Transport for NSW, Transport Victoria, Translink, Transperth, Adelaide Metro, Transport Canberra, Metro Tasmania, NT).

Usage: python3 scripts/build_gtfs.py <state> site/data feed.zip [feed2.zip ...]

Writes  site/data/<state>/<city>/<BUS>.json  (one file per bus number per city)
and     site/data/<state>/<city>/index.json  (list of bus numbers in that city).
Each route file lists the directions/variants of that bus number with the
shape encoded as a Google polyline (precision 5, about 1 m).
"""
import csv, io, itertools, json, math, os, re, sys, zipfile, collections, datetime

# Per state: who publishes the timetables, the prefix of route ids, and the cities offered in the app:
# (id, lat, lon, max distance in km from centre). A shape belongs to the nearest city within reach.
STATES = {
    "nsw": {"source": "Transport for NSW", "prefix": "tfnsw",
            "cities": [("sydney", -33.8688, 151.2093, 75), ("newcastle", -32.9283, 151.7817, 55),
                       ("centralcoast", -33.4269, 151.3417, 40), ("wollongong", -34.4278, 150.8931, 45)]},
    "vic": {"source": "Transport Victoria", "prefix": "ptv",
            "cities": [("melbourne", -37.8136, 144.9631, 60), ("geelong", -38.1499, 144.3617, 30),
                       ("ballarat", -37.5622, 143.8503, 25), ("bendigo", -36.7570, 144.2794, 25)]},
    "qld": {"source": "Translink", "prefix": "tl",
            "cities": [("brisbane", -27.4698, 153.0251, 60), ("goldcoast", -28.0167, 153.4000, 35),
                       ("sunshinecoast", -26.6500, 153.0667, 40), ("toowoomba", -27.5606, 151.9539, 25),
                       ("cairns", -16.9186, 145.7781, 40), ("townsville", -19.2590, 146.8169, 35)]},
    # one feed for Transperth and the TransRegional town buses
    "wa": {"source": "Public Transport Authority of WA", "prefix": "pta",
           "cities": [("perth", -31.9505, 115.8605, 75), ("mandurah", -32.5269, 115.7217, 25),
                      ("bunbury", -33.3271, 115.6414, 25), ("busselton", -33.6528, 115.3455, 20),
                      ("albany", -35.0228, 117.8814, 25), ("geraldton", -28.7774, 114.6148, 25),
                      ("kalgoorlie", -30.7489, 121.4658, 25)]},
    # one feed for Adelaide Metro and the regional town and country buses
    "sa": {"source": "Adelaide Metro", "prefix": "am",
           "cities": [("adelaide", -34.9285, 138.6007, 50), ("murraybridge", -35.1197, 139.2734, 20),
                      ("victorharbor", -35.5523, 138.6216, 20), ("mountgambier", -37.8284, 140.7807, 20),
                      ("whyalla", -33.0327, 137.5648, 20), ("portaugusta", -32.4936, 137.7743, 20),
                      ("portpirie", -33.1858, 138.0169, 15), ("portlincoln", -34.7212, 135.8580, 20)]},
    "act": {"source": "Transport Canberra", "prefix": "tc",
            "cities": [("canberra", -35.2809, 149.1300, 40)]},
    # one feed per region: Hobart, Launceston, Burnie (north-west coast)
    "tas": {"source": "Metro Tasmania", "prefix": "mt",
            "cities": [("hobart", -42.8821, 147.3272, 40), ("launceston", -41.4332, 147.1441, 40),
                       ("burnie", -41.0526, 145.9061, 40)]},
    # one feed each for Darwin (with Palmerston) and Alice Springs
    "nt": {"source": "NT Department of Logistics and Infrastructure", "prefix": "nt",
           "cities": [("darwin", -12.4634, 130.8456, 45), ("alicesprings", -23.6980, 133.8807, 25)]},
}
CITIES = []
MIN_SHARE = 0.02   # keep regular variants that run at least 2% of the bus number's trips in that city
MAX_VARIANTS = 8
MAX_SCHOOL = 30    # school routes are always kept (they run only a few trips a day)
SCHOOL_TYPE = "712"

def safe(bus):
    return re.sub(r"[^A-Z0-9]", "_", re.sub(r"\s+", "", bus.upper()))

def km(a1, o1, a2, o2):
    k = math.cos(math.radians((a1 + a2) / 2))
    return math.hypot((a1 - a2) * 111.32, (o1 - o2) * 111.32 * k)

def encode(points):
    out, plat, plon = [], 0, 0
    for lat, lon in points:
        ilat, ilon = round(lat * 1e5), round(lon * 1e5)
        for v in (ilat - plat, ilon - plon):
            v = ~(v << 1) if v < 0 else v << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1f)) + 63)); v >>= 5
            out.append(chr(v + 63))
        plat, plon = ilat, ilon
    return "".join(out)

def rows(z, name):
    with z.open(name) as f:
        lines = io.TextIOWrapper(f, encoding="utf-8-sig")
        first = next((l for l in lines if l.strip()), "")      # Alice Springs' files start with a blank line
        rd = csv.DictReader(itertools.chain([first], lines))
        if rd.fieldnames:   # Transperth writes "shape_id, shape_pt_lat, ..." style headers
            rd.fieldnames = [h.strip().strip('"').lower() for h in rd.fieldnames]
        yield from rd

def main(state, out_dir, zip_paths):
    st = STATES[state]; CITIES[:] = st["cities"]
    trips = collections.Counter(); heads = collections.defaultdict(collections.Counter); rdesc = {}
    routes, ends, shape_zip = {}, {}, {}
    for i, p in enumerate(zip_paths):
        # the main feed's ids as they are; others by the feed's name (CNS_GTFS.zip -> "CNS.", 6/google_transit.zip -> "6.")
        stem = os.path.splitext(os.path.basename(p))[0]
        label = os.path.basename(os.path.dirname(os.path.abspath(p))) if stem == "google_transit" else stem.split("_")[0]
        read_feed(zipfile.ZipFile(p), "" if i == 0 else label + ".", routes, trips, heads, rdesc, ends, shape_zip)
    build(state, st, out_dir, routes, trips, heads, rdesc, ends, shape_zip)

def is_bus(r):
    t = (r.get("route_type") or "3").strip()
    if re.fullmatch(r"[A-Za-z ]+ ferry", (r.get("route_long_name") or "").strip(), re.I):
        return False      # a ferry filed as a bus (Hobart's "Derwent Ferry"); "Teneriffe Ferry via City" buses stay
    return t == "3" or (t.isdigit() and 700 <= int(t) < 800)

def read_feed(z, ns, routes, trips, heads, rdesc, ends, shape_zip):
    """Several feeds (Victoria: Melbourne and regional buses; Queensland: one per region) are read
    into one set of tables. Ids of the second and later feeds get a prefix (ns), as they may repeat.
    Only buses are kept (Queensland's main feed also has trains, ferries and trams)."""
    for r in rows(z, "routes.txt"):
        if is_bus(r): routes[ns + r["route_id"]] = r

    # count trips per (route_id, direction, shape) and remember the most common headsign
    for t in rows(z, "trips.txt"):
        if not t.get("shape_id") or ns + t["route_id"] not in routes:
            continue
        k = (ns + t["route_id"], t.get("direction_id") or "0", ns + t["shape_id"])
        trips[k] += 1
        heads[k][(t.get("trip_headsign") or "").strip()] += 1
        if t.get("route_direction"):
            rdesc[k] = t["route_direction"].strip()

    # pass 1 over shapes: first and last point of every shape, to place it in a city
    for r in rows(z, "shapes.txt"):
        p = (float(r["shape_pt_lat"]), float(r["shape_pt_lon"]))
        sid = ns + r["shape_id"]
        e = ends.get(sid)
        if e is None:
            ends[sid] = [p, p]; shape_zip[sid] = (z, ns)
        else:
            e[1] = p

def build(state, st, out_dir, routes, trips, heads, rdesc, ends, shape_zip):
    def city_of(sid):
        e = ends.get(sid)
        if not e:
            return None
        mid = ((e[0][0] + e[1][0]) / 2, (e[0][1] + e[1][1]) / 2)
        dist_km, c = min((km(mid[0], mid[1], c[1], c[2]), c) for c in CITIES)
        return c[0] if dist_km <= c[3] else None

    # group by (city, bus number) and choose variants within each city
    by_bus = collections.defaultdict(list)
    for (rid, d, sid), n in trips.items():
        c = city_of(sid)
        if c:
            by_bus[(c, routes[rid]["route_short_name"].strip())].append((n, rid, d, sid))
    chosen = {}
    for key, vs in by_bus.items():
        vs.sort(reverse=True)
        school = [v for v in vs if routes[v[1]]["route_type"] == SCHOOL_TYPE][:MAX_SCHOOL]
        regular = [v for v in vs if routes[v[1]]["route_type"] != SCHOOL_TYPE]
        total = sum(v[0] for v in regular)
        keep = [v for v in regular if v[0] / total >= MIN_SHARE][:MAX_VARIANTS] if regular else []
        chosen[key] = keep + school or vs[:1]
    want = {v[3] for keep in chosen.values() for v in keep}

    shapes = collections.defaultdict(list)
    for z, ns in {shape_zip[s] for s in want if s in shape_zip}:
      for r in rows(z, "shapes.txt"):
        if ns + r["shape_id"] in want:
            shapes[ns + r["shape_id"]].append((int(r["shape_pt_sequence"]), float(r["shape_pt_lat"]), float(r["shape_pt_lon"])))
    for s in shapes.values():
        s.sort()

    updated = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    per_city = collections.defaultdict(lambda: collections.defaultdict(list))
    for (city_id, bus), keep in chosen.items():
        # main shape per direction = most trips in that direction
        main_dirs = {}
        for n, rid, d, sid in keep:
            main_dirs.setdefault((rid, d), sid)
        for n, rid, d, sid in keep:
            pts = [(p[1], p[2]) for p in shapes.get(sid, [])]
            if len(pts) < 2:
                continue
            length = sum(km(*pts[i], *pts[i + 1]) for i in range(len(pts) - 1))
            r = routes[rid]
            per_city[city_id][bus].append({
                "id": f"{st['prefix']}-{sid}", "dir": d,
                "headsign": heads[(rid, d, sid)].most_common(1)[0][0] or r["route_long_name"],
                "desc": rdesc.get((rid, d, sid)) or r["route_long_name"],
                "main": main_dirs[(rid, d)] == sid, "trips": n,
                "school": r["route_type"] == SCHOOL_TYPE,
                "km": round(length, 2), "poly": encode(pts)})

    total_files = 0
    for city, buses in per_city.items():
        cdir = os.path.join(out_dir, state, city)
        os.makedirs(cdir, exist_ok=True)
        index = []
        for bus, variants in buses.items():
            # the same route line run by two operators (Melbourne) is listed once
            seen = {}
            for v in sorted(variants, key=lambda v: -v["trips"]):
                if v["poly"] in seen: seen[v["poly"]]["trips"] += v["trips"]; seen[v["poly"]]["main"] |= v["main"]
                else: seen[v["poly"]] = v
            variants = list(seen.values())
            variants.sort(key=lambda v: (v["school"], v["desc"], v["dir"], not v["main"], -v["trips"]))
            with open(os.path.join(cdir, safe(bus) + ".json"), "w") as f:
                json.dump({"bus": bus, "city": city, "source": st["source"], "updated": updated,
                           "directions": variants}, f, separators=(",", ":"))
            index.append(bus)
            total_files += 1
        with open(os.path.join(cdir, "index.json"), "w") as f:
            json.dump({"updated": updated, "buses": sorted(index, key=lambda b: (len(b), b))}, f, separators=(",", ":"))
        print(f"{city}: {len(index)} bus numbers")
    print(f"wrote {total_files} route files")

if __name__ == "__main__":
    if len(sys.argv) < 4 or sys.argv[1] not in STATES: sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2], sys.argv[3:])
