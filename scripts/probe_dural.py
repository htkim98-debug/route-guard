"""Temporary: roads around CDC/Hillsbus Dural depot, and bus routes into it (driver's report)."""
import json, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_guide import decode
from valhalla import Actor
A = Actor(os.path.join(sys.argv[1], "valhalla.json"))
J = lambda r: json.loads(r) if isinstance(r, str) else r
if os.path.exists("depots.json"):
    for d in json.load(open("depots.json")):
        if abs(d["lat"] + 33.697) < 0.01 and abs(d["lon"] - 151.031) < 0.01: print("DEPOT", d)
seen = {}
for i in range(-12, 13):
    for k in range(-12, 13):
        lat, lon = -33.6968 + i * 0.0002, 151.0310 + k * 0.00025
        try: j = J(A.locate(json.dumps({"locations": [{"lat": lat, "lon": lon}], "costing": "bus", "verbose": True})))
        except Exception as ex: continue
        for e in j[0].get("edges") or []:
            ei, ed = e.get("edge_info") or {}, e.get("edge") or {}
            key = (ei.get("way_id"), json.dumps(ei.get("shape"))[:40], ed.get("forward"))
            if key in seen: continue
            pts = decode(ei["shape"], 1e6) if ei.get("shape") else []
            seen[key] = 1
            print("EDGE way", ei.get("way_id"), [n.get("value", n) if isinstance(n, dict) else n for n in ei.get("names") or []],
                  "use", ed.get("use"), "cls", (ed.get("classification") or {}).get("classification"),
                  "fw", ed.get("forward"), "acc", ed.get("access"), "speed", ed.get("speed"),
                  "pts", [(round(p[0], 5), round(p[1], 5)) for p in (pts if len(pts) < 8 else pts[:3] + pts[-3:])])
def route(to, label, frm=(-33.69900, 151.02860, 30)):
    locs = [{"lat": frm[0], "lon": frm[1], "heading": frm[2], "heading_tolerance": 60}, dict(to)]
    try: j = J(A.route(json.dumps({"locations": locs, "costing": "bus", "costing_options": {"bus": {"height": 3.5, "width": 2.55}}, "units": "kilometers"})))
    except Exception as ex: print("ROUTE", label, "FAILED", str(ex)[:200]); return
    leg = j["trip"]["legs"][0]; pts = decode(leg["shape"], 1e6)
    print("ROUTE", label, round(j["trip"]["summary"]["length"] * 1000), "m")
    for m in leg["maneuvers"]: print("   ", m["instruction"], "@", [(round(p[0], 5), round(p[1], 5)) for p in pts[m["begin_shape_index"]:m["begin_shape_index"] + 1]])
    print("    tail", [(round(p[0], 5), round(p[1], 5)) for p in pts[-12:]])
route({"lat": -33.6970, "lon": 151.0318}, "centre-guess")
for h in (80, 100, 120):
    route({"lat": -33.69684, "lon": 151.03050, "heading": h, "heading_tolerance": 45}, f"entry h{h}")
route({"lat": -33.69689, "lon": 151.03073, "heading": 100, "heading_tolerance": 45}, "entry-in h100")
route({"lat": -33.69650, "lon": 151.03055, "heading": 195, "heading_tolerance": 45}, "newline-sb h195")
route({"lat": -33.69670, "lon": 151.03045, "heading": 195, "heading_tolerance": 45}, "newline-sb2 h195")
route({"lat": -33.69706, "lon": 151.03206}, "inside-park")
route({"lat": -33.69706, "lon": 151.03206}, "inside-park from north", frm=(-33.6930, 151.0330, 200))
