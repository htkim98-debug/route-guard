#!/usr/bin/env python3
"""Automatic check of the turn guidance written into the route files: finds directions that look wrong
without anyone driving the route, so they can be looked at and fixed in groups.

Usage: python3 scripts/audit_guide.py <data_dir> [report.md]

Checks (each place is counted once, however many routes and directions pass it):
  rbt_exit     roundabout exit number that doesn't fit the way the bus turns ("turn right, fifth exit")
  wrong_side   "turn left" where the route line turns right, or the other way round
  no_bend      "turn left/right" where the route line hardly bends
  nameless     a turn with no road name ("turn right")
  close        two directions under 25 m apart (said as one, or one is lost)
  repeat       the same direction twice within 150 m
  uturn        "make a U-turn" in the middle of a route
  straight_bends  "go straight" where the route line turns
  same_road    "turn onto X" while the bus is already on X
  split_turn   "turn right" then "turn right onto X" within 150 m: one turn said twice
"""
import collections, glob, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_guide import decode, cum_dist, bearing, turn, ORDINAL, seg_len, ONTO_RE, ROAD_RE, road_key  # noqa: E402

DETAIL = []
NAMELESS = re.compile(r"^(turn|bear|keep) (left|right)$|^make a u-turn$", re.I)
RBT = re.compile(r"^at the roundabout, (go straight ahead|turn (left|right)|go all the way around), (\w+) exit")


def check(pts, cum, man, start=None):
    out = []
    cur = road_key(start); before = set(); last_nameless = None
    total = cum[-1]
    def at(s):
        s = max(0, min(total, s)); lo, hi = 0, len(cum) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if cum[mid] <= s: lo = mid
            else: hi = mid
        t = 0 if cum[hi] == cum[lo] else (s - cum[lo]) / (cum[hi] - cum[lo])
        return (pts[lo][0] + t * (pts[hi][0] - pts[lo][0]), pts[lo][1] + t * (pts[hi][1] - pts[lo][1]))
    def bend(s, a=50, b=12):
        return turn(bearing(at(s - a), at(s - b)), bearing(at(s + b), at(s + a)))
    prev = None
    for k, (s, dr, text) in enumerate(man):
        t = text.strip()
        m = RBT.match(t)
        if m:
            how, ex = m.group(1), m.group(3)
            n = ORDINAL.index(ex) + 1 if ex in ORDINAL else None
            if n:
                bad = (("right" in how and (n >= 5 or n == 1)) or ("left" in how and n >= 3)
                       or (how.startswith("go straight") and n >= 4) or ("all the way" in how and n <= 2))
                if bad: out.append(("rbt_exit", s, t))
        elif re.match(r"^turn (left|right)\b", t, re.I) and seg_len(cum, s) > 40:
            pass                    # the line is drawn in long straight pieces here: it can't tell which way a corner goes
        elif re.match(r"^turn (left|right)\b", t, re.I):
            net = bend(s)
            if ("right" in t.split()[1] and net < -35) or ("left" in t.split()[1] and net > 35):
                out.append(("wrong_side", s, f"{t}  [line turns {round(net)} deg]"))
            elif abs(net) < 12 and abs(bend(s, 80, 20)) < 12:
                out.append(("no_bend", s, f"{t}  [line turns {round(net)} deg]"))
        if re.match(r"^go straight\b", t) and 100 < s < total - 100:
            b1, b2 = bend(s, 30, 8), bend(s, 80, 20)
            if b1 * b2 > 0 and min(abs(b1), abs(b2)) >= 45 and max(abs(b1), abs(b2)) <= 160:
                out.append(("straight_bends", s, f"{t}  [line turns {round(b2)} deg]"))
        if NAMELESS.match(t) and 300 < s < total - 300: out.append(("nameless", s, t))
        if t.lower().startswith("make a u-turn") and 300 < s < total - 300: out.append(("uturn", s, t))
        mo = ONTO_RE.match(t)
        mo2 = re.match(r"^(go straight|continue) onto (.+?)\.?$", t)
        if mo2 and cur and road_key(mo2.group(2)) & cur and abs(bend(s, 40, 10)) < 45:
            out.append(("same_road", s, f"{t}  [already on it]"))
        if mo and cur and road_key(mo.group(3)) & cur:
            out.append(("same_road", s, f"{t}  [already on it; line turns {round(bend(s, 60, 15))} deg]"))
        if mo and before and road_key(mo.group(3)) & before and last_nameless is not None and s - last_nameless <= 400 \
                and abs(bend(last_nameless, 30, 8)) < 20 and abs(turn(bearing(at(last_nameless - 60), at(last_nameless - 20)), bearing(at(s + 20), at(s + 60)))) < 45:
            out.append(("detour", s, f"{t}  [{round(s - last_nameless)} m after a nameless turn, back onto the same road]"))
        mr = ROAD_RE.search(t)
        if mr: cur = road_key(mr.group(1)); before = set(); last_nameless = None
        elif NAMELESS.match(t):
            if cur: before = cur
            cur = set(); last_nameless = s
        if prev and NAMELESS.match(prev[2].strip()) and s - prev[0] <= 150 and re.match(r"^(turn|bear|keep) (left|right) onto", t) \
                and prev[2].split()[1] == t.split()[1]:
            out.append(("split_turn", s, f"{prev[2].strip()}  +  {t}  [{round(s - prev[0])} m]"))
        if prev:
            if s - prev[0] < 25: out.append(("close", s, f"{prev[2]}  +  {t}  [{round(s - prev[0])} m]"))
            elif s - prev[0] < 150 and prev[2].strip() == t: out.append(("repeat", s, f"{t}  [{round(s - prev[0])} m apart]"))
        prev = (s, dr, text)
    res = [(kind, s, txt, at(s)) for kind, s, txt in out]
    if os.environ.get("AUDIT_DETAIL"):         # every place of these kinds, with what is said around it, for working out why
        for kind, s, txt, p in res:
            if kind not in ("wrong_side", "uturn", "no_bend", "straight_bends", "same_road", "split_turn", "detour"): continue
            k = next(i for i, m in enumerate(man) if abs(m[0] - s) < 1e-6 or m[0] == s)
            ctx = [f"{round(m[0] - s)}m {m[2]}" for m in man[max(0, k - 2):k + 3]]
            DETAIL.append({"kind": kind, "s": round(s), "total": round(total), "text": txt, "at": [round(p[0], 5), round(p[1], 5)],
                           "bend30": round(bend(s, 30, 8)), "bend80": round(bend(s, 80, 20)), "ctx": ctx})
    return res


def main(data_dir, report=None):
    files = sorted(f for f in glob.glob(os.path.join(data_dir, "*", "*", "*.json")) if not f.endswith("index.json"))
    places = collections.defaultdict(dict)         # kind -> (lat, lon rounded) -> example
    n_dirs = n_man = 0
    for fn in files:
        with open(fn) as f: d = json.load(f)
        for v in d["directions"]:
            g = v.get("guide")
            if not g or not g.get("man"): continue
            n_dirs += 1; n_man += len(g["man"])
            pts = decode(v["poly"]); cum = cum_dist(pts)
            n0 = len(DETAIL)
            found = check(pts, cum, g["man"], g.get("start"))
            for x in DETAIL[n0:]: x.update(city=d["city"], bus=d["bus"], to=v["headsign"])
            for kind, s, txt, p in found:
                key = (round(p[0], 4), round(p[1], 4))
                ex = places[kind].get(key)
                if ex: ex["routes"] += 1
                else: places[kind][key] = {"city": d["city"], "bus": d["bus"], "to": v["headsign"], "km": round(s / 1000, 2),
                                           "text": txt, "lat": round(p[0], 5), "lon": round(p[1], 5), "routes": 1}
    lines = [f"# Turn guidance check", "", f"{n_dirs} route directions, {n_man} directions said.", "",
             "| check | places | |", "|---|---|---|"]
    desc = {"rbt_exit": "roundabout exit number doesn't fit the turn", "wrong_side": "left/right opposite to the route line",
            "no_bend": "turn where the route line hardly bends", "nameless": "turn with no road name",
            "close": "two directions under 25 m apart", "repeat": "same direction twice within 150 m",
            "uturn": "U-turn in the middle of a route", "straight_bends": "\"go straight\" where the route line turns",
            "same_road": "turn onto the road the bus is already on",
            "split_turn": "one turn said twice (a nameless turning lane, then the road)",
            "detour": "a nameless turn and a turn back onto the same road where the route goes on"}
    for kind in desc: lines.append(f"| {kind} | {len(places[kind])} | {desc[kind]} |")
    for kind in desc:
        rows = sorted(places[kind].values(), key=lambda r: (-r["routes"], r["city"], r["bus"]))
        if not rows: continue
        by_city = collections.Counter(r["city"] for r in rows)
        lines += ["", f"## {kind}: {desc[kind]} ({len(rows)} places)", "",
                  "by city: " + ", ".join(f"{c} {n}" for c, n in by_city.most_common()), ""]
        for r in rows[:25]:
            lines.append(f"- {r['city']} {r['bus']} to {r['to']}, {r['km']} km: \"{r['text']}\" ({r['lat']},{r['lon']}) x{r['routes']}")
    text = "\n".join(lines) + "\n"
    print(text)
    print("AUDIT " + json.dumps({k: len(places[k]) for k in desc}))
    if report:
        with open(report, "w") as f: f.write(text)
    seen = set()
    for x in DETAIL:                           # one line per place
        key = (x["kind"], round(x["at"][0], 4), round(x["at"][1], 4))
        if key in seen: continue
        seen.add(key); print("DETAIL " + json.dumps(x))


if __name__ == "__main__":
    main(*sys.argv[1:])
