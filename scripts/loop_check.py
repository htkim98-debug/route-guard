#!/usr/bin/env python3
"""Check of the app's "Loop back here" on the road map: from a stand, round the block and back to the same
spot facing the same way, asked the way the app asks (start and end with the bus's heading, points round
about passed as "through" so there is no turning back there).

Big interchanges round the country are tried with the bus facing each of four ways; a way the road map
has no road for is skipped. For each, the shortest loop without a U-turn is printed, and every stand and
way where none was found is listed at the end (LOOP FAIL), with the turns of the loops left out.

Usage: python3 scripts/loop_check.py <valhalla_dir>
"""
import json, math, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_guide import write_config  # noqa: E402

# (name, lat, lon): a point on the road by the stands (the bus may face either way)
STANDS = [
    ("Parramatta, Argyle St", -33.81785, 151.00560),
    ("Parramatta Stand A, Argyle St", -33.81750, 151.00478, (130, 310)),
    ("Castle Hill, Old Castle Hill Rd", -33.73205, 151.00490),
    ("Hornsby, Station St", -33.70250, 151.09826),
    ("Blacktown Station", -33.76850, 150.90640),
    ("Liverpool Station", -33.92640, 150.92560),
    ("Penrith Station", -33.75060, 150.69410),
    ("Bankstown", -33.91770, 151.03420),
    ("Chatswood", -33.79690, 151.18060),
    ("Bondi Junction", -33.89150, 151.24750),
    ("Burwood", -33.87730, 151.10360),
    ("Rouse Hill Town Centre", -33.69070, 150.92330),
    ("Macquarie Park", -33.77680, 151.11800),
    ("Wynyard, York St", -33.86600, 151.20540),
    ("Hurstville", -33.96700, 151.10270),
    ("Sutherland", -34.03100, 151.05750),
    ("Manly Wharf", -33.80050, 151.28460),
    ("Campbelltown", -34.06450, 150.81440),
    ("Newcastle Interchange", -32.92590, 151.75700),
    ("Wollongong Station", -34.42520, 150.89350),
    ("Box Hill", -37.81930, 145.12180),
    ("Frankston", -38.14280, 145.12590),
    ("Dandenong", -37.98950, 145.20940),
    ("Footscray", -37.80100, 144.90200),
    ("Chermside", -27.38580, 153.03060),
    ("Garden City", -27.56290, 153.08170),
    ("Joondalup Station", -31.74460, 115.76800),
    ("Fremantle", -32.05390, 115.74420),
    ("Adelaide, Currie St", -34.92380, 138.59600),
    ("Tea Tree Plaza", -34.83290, 138.68890),
    ("Canberra City, Alinga St", -35.27860, 149.13000),
    ("Woden", -35.34500, 149.08700),
    ("Hobart, Elizabeth St", -42.88280, 147.32950),
]
# kept in step with LOOP_TRIES in index.html: near first, the wider ring only when nothing near worked
TRIES = [(180, 40, True), (0, 250), (-90, 200), (90, 200), (-45, 250), (45, 250),
         (0, 500), (-90, 500), (90, 500), (-45, 700), (45, 700), (0, 900), (-90, 900), (90, 900),
         (-135, 700), (135, 700), (180, 600), (0, 1300), (-90, 1300), (90, 1300), (-45, 1300), (45, 1300)]
WIDE = 14


def offset(lat, lon, brg, m):
    r = math.radians(brg)
    return lat + m * math.cos(r) / 111320, lon + m * math.sin(r) / (111320 * math.cos(math.radians(lat)))


def route(actor, req):
    try:
        j = actor.route(json.dumps(req)); j = json.loads(j) if isinstance(j, str) else j
    except Exception:          # noqa: BLE001
        return None
    man = [x["instruction"].rstrip(".") for leg in j["trip"]["legs"] for x in leg["maneuvers"]]
    return j["trip"]["summary"]["length"], man


def loop(actor, lat, lon, h):
    """(best (km, turns), tried, U-turn loops) the way the app picks: shortest without a U-turn, up to 8 km."""
    best, tried, left = None, 0, []
    dbg = bool(os.environ.get("LOOP_DEBUG")) and abs(lat - float(os.environ.get("LOOP_DEBUG") or 0)) < 1e-4
    for i, (db, m, *facing) in enumerate(TRIES):
        if i == WIDE and best and not dbg: break
        v = offset(lat, lon, h + db, m)
        r = route(actor, {"locations": [{"lat": lat, "lon": lon, "heading": h, "heading_tolerance": 45},
                                        dict({"lat": round(v[0], 6), "lon": round(v[1], 6), "type": "through"},
                                             **({"heading": h, "heading_tolerance": 45} if facing else {})),
                                        {"lat": lat, "lon": lon, "heading": h, "heading_tolerance": 45}],
                          "costing": "bus", "units": "kilometers"})
        if dbg:
            print(f"  try {db},{m} via {v[0]:.5f},{v[1]:.5f}: " + (f"{r[0]:.2f} km " + " / ".join(r[1]) if r else "no route"))
        if not r: continue
        tried += 1
        km, man = r
        if any("U-turn" in t for t in man): left.append(r); continue
        if km <= 8 and (best is None or km < best[0]): best = r
        if best and best[0] < 1.5 and not dbg: break
    return best, tried, left


def faces(actor, lat, lon, h):
    """Is there a road here the bus could face this way on? (a short drive ahead with no turning round)"""
    v = offset(lat, lon, h, 200)
    r = route(actor, {"locations": [{"lat": lat, "lon": lon, "heading": h, "heading_tolerance": 30},
                                    {"lat": round(v[0], 6), "lon": round(v[1], 6)}],
                      "costing": "bus", "units": "kilometers"})
    return bool(r) and not any("U-turn" in t for t in r[1]) and r[0] < 1.0


def main(vdir):
    from valhalla import Actor
    actor = Actor(write_config(vdir))
    ok = 0
    fails = []
    for name, lat, lon, *hs in STANDS:
        for h in (hs[0] if hs else (0, 90, 180, 270)):
            if not faces(actor, lat, lon, h): continue
            best, tried, left = loop(actor, lat, lon, h)
            if best:
                ok += 1
                print(f"LOOP {name} facing {h}: {best[0]:.2f} km  " + " / ".join(best[1]))
            else:
                fails.append((name, h, left))
                print(f"LOOP {name} facing {h}: none ({tried} tried, {len(left)} with a U-turn)")
    print(f"LOOP SUMMARY: a loop found at {ok} of {ok + len(fails)} stand directions")
    for name, h, left in fails:
        print(f"LOOP FAIL {name} facing {h}")
        for km, man in sorted(left)[:2]: print(f"    {km:.2f} km: " + " / ".join(man))


if __name__ == "__main__":
    main(*sys.argv[1:])
