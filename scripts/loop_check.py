#!/usr/bin/env python3
"""Check of the app's "Loop back here" on the road map: from a stand, round the block and back to the same
spot facing the same way, asked the way the app asks (start and end with the bus's heading, points round
about passed as "through" so there is no turning back there). Prints the shortest loop for each stand.

Usage: python3 scripts/loop_check.py <valhalla_dir>
"""
import json, math, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_guide import write_config  # noqa: E402

# (name, lat, lon, heading the bus faces at the stand)
STANDS = [
    ("Parramatta Station, Argyle St eastbound", -33.81785, 151.00560, 90),
    ("Parramatta Station, Argyle St westbound", -33.81772, 151.00600, 270),
    ("Castle Hill, Old Castle Hill Rd northbound", -33.73205, 151.00490, 0),
    ("Castle Hill, Old Castle Hill Rd southbound", -33.73205, 151.00490, 180),
    ("Hornsby Station, Station St", -33.70250, 151.09826, 200),
]
TRIES = [(0, 500), (-90, 500), (90, 500), (-45, 700), (45, 700), (0, 900), (-90, 900), (90, 900)]


def offset(lat, lon, brg, m):
    r = math.radians(brg)
    return lat + m * math.cos(r) / 111320, lon + m * math.sin(r) / (111320 * math.cos(math.radians(lat)))


def main(vdir):
    from valhalla import Actor
    actor = Actor(write_config(vdir))
    for name, lat, lon, h in STANDS:
        best = None
        for db, m in TRIES:
            v = offset(lat, lon, h + db, m)
            req = {"locations": [{"lat": lat, "lon": lon, "heading": h, "heading_tolerance": 45},
                                 {"lat": round(v[0], 6), "lon": round(v[1], 6), "type": "through"},
                                 {"lat": lat, "lon": lon, "heading": h, "heading_tolerance": 45}],
                   "costing": "bus", "units": "kilometers"}
            try:
                j = actor.route(json.dumps(req)); j = json.loads(j) if isinstance(j, str) else j
            except Exception as ex:      # noqa: BLE001
                print(f"LOOP {name} try {db},{m}: no route ({str(ex)[:120]})"); continue
            man = [x["instruction"] for leg in j["trip"]["legs"] for x in leg["maneuvers"]]
            km = j["trip"]["summary"]["length"]
            uturn = any("U-turn" in t for t in man)
            print(f"LOOP {name} try {db},{m}: {km:.2f} km{' (U-turn, not used)' if uturn else ''}")
            if uturn: print("    " + " / ".join(t.rstrip(".") for t in man))
            if not uturn and km <= 8 and (best is None or km < best[0]): best = (km, man)
        if best:
            print(f"LOOP BEST {name}: {best[0]:.2f} km")
            for t in best[1]: print(f"    {t}")
        else: print(f"LOOP BEST {name}: none")


if __name__ == "__main__":
    main(*sys.argv[1:])
