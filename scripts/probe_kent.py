"""One-off check (branch only): why the way to the start of 652X avoided Kent Street northbound."""
import glob, json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
import build_guide as B
from valhalla import Actor
A = Actor(B.write_config("valhalla"))
start = None
for fn in glob.glob("site/data/*/*/*.json"):
    if fn.endswith("index.json"): continue
    d = json.load(open(fn))
    if d.get("bus") != "652X": continue
    for v in d["directions"]:
        p = B.decode(v["poly"]); print("DIR", d["city"], v["headsign"], "first", p[0], "second", p[3])
        if "Pennant" in v["headsign"] and p[0][0] > -33.869:
            k = 1
            while k < len(p) - 1 and B.dist(p[0], p[k]) < 40: k += 1
            start = (p[0], B.bearing(p[0], p[k]))
print("START", start)
(s, h) = start
bus = {"bus": {"height": 3.5, "width": 2.55}}
def route(locs, label):
    req = {"locations": locs, "costing": "bus", "costing_options": bus, "units": "kilometers", "language": "en-US"}
    try:
        j = json.loads(A.route(json.dumps(req)))
        leg = j["trip"]["legs"][0]
        print("ROUTE", label, round(j["trip"]["summary"]["length"] * 1000), "m")
        for m in leg["maneuvers"]: print("   ", m["type"], m.get("instruction"))
        print("   SHAPE", leg["shape"])
    except Exception as e: print("ROUTE", label, "ERROR", e)
fr = {"lat": -33.87222, "lon": 151.20487}
fr2 = {"lat": -33.86826, "lon": 151.20434}
fr3 = {"lat": -33.86879, "lon": 151.20415}
for f, lab in ((fr2, "from 17:20:16 (reroute)"), (fr3, "from 17:20:10 (reroute)")):
    route([dict(f, heading=0, heading_tolerance=60), {"lat": s[0], "lon": s[1], "heading": round(h) % 360, "heading_tolerance": 45}], lab)
    route([dict(f, heading=0, heading_tolerance=60), {"lat": s[0], "lon": s[1]}], lab + " no end heading")
route([fr, {"lat": s[0], "lon": s[1], "heading": round(h) % 360, "heading_tolerance": 45}], "app (start heading)")
route([fr, {"lat": s[0], "lon": s[1]}], "no heading")
route([dict(fr, heading=0, heading_tolerance=60), {"lat": s[0], "lon": s[1], "heading": round(h) % 360, "heading_tolerance": 45}], "bus facing north")
# Kent Street northbound as the bus drove it: which edges, and are they open to buses that way?
line = [(-33.87222, 151.20487), (-33.87089, 151.20478), (-33.86985, 151.20466), (-33.86862, 151.20428), (-33.86769, 151.20436), (-33.86705, 151.20433), (-33.86657, 151.20433)]
req = {"shape": [{"lat": a, "lon": b} for a, b in line], "costing": "bus", "costing_options": bus, "shape_match": "map_snap",
       "filters": {"attributes": ["edge.names", "edge.way_id", "edge.traversability", "edge.use", "edge.length", "edge.begin_heading", "edge.road_class", "edge.bicycle_type", "edge.lane_count"], "action": "include"}}
try:
    j = json.loads(A.trace_attributes(json.dumps(req)))
    for e in j.get("edges", []): print("EDGE", e)
except Exception as e: print("TRACE ERROR", e)
for la, lo in line[3:] + [tuple(s), (-33.86514, 151.20485)]:
    try:
        j = json.loads(A.locate(json.dumps({"locations": [{"lat": la, "lon": lo}], "costing": "bus", "verbose": True})))
        for loc in j:
            for e in (loc.get("edges") or [])[:4]:
                ei = e.get("edge_info", {}); ed = e.get("edge", {})
                print("LOCATE", la, lo, ei.get("names"), "way", ei.get("way_id"), "fwd" , e.get("forward"), "access", ed.get("access"), "use", ed.get("use"), "classification", ed.get("classification"))
    except Exception as e: print("LOCATE ERROR", e)
