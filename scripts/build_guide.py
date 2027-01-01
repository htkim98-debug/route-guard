#!/usr/bin/env python3
"""Turn guidance for every route, worked out once at build time, plus a check of every route.

Each route shape from the timetables is matched to OpenStreetMap roads with Valhalla (bus mode),
the same way the app used to do on the phone while driving. The turns (street names, exits,
"keep left", roundabouts) are written into the route files, so the phone needs no map server.
The check lists routes where the road map can't follow the timetable line, or where the two are
far apart (bus lanes, new roads, map errors): the places where guidance or off-route alarms may
go wrong.

Usage:
  python3 scripts/build_guide.py tiles  <valhalla_dir> <region.osm.pbf> [more.osm.pbf ...]
  python3 scripts/build_guide.py guide  <data_dir> <valhalla_dir> <cache.json> <report_dir>
"""
import collections, bisect, glob, re, hashlib, json, math, multiprocessing as mp, os, subprocess, sys, time

CHUNK_M = 8000            # match long routes in pieces of about this length
DIFF_M = 35               # road map further than this from the timetable line ...
DIFF_LEN = 100            # ... for at least this many metres is reported
ROAD_TYPES = {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 23, 24, 26}
RIGHT = {9, 10, 11, 18, 20, 23}
LEFT = {14, 15, 16, 19, 21, 24}
ORDINAL = ["first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth"]
CACHE_V = 18.1              # 2: map-matching detours into side streets removed; 3: loops placed in order, roundabout angles;
                           # 4: "turn around" where the route goes to the end of a road and back; 5: slight bends said as "go straight"; 6: tangles of turns said as one; 8: long gaps in country timetables filled in where needed; 9: "turn" where the route carries on the same way said as "go straight" or "bear"; 10: the road a roundabout is left onto; 11: bus-only roads, pieces cut smaller where the map can't follow; 12: kept within 40 m of the line there; 13: forks left out of the directions; 17.9: straight on or a turn at roundabouts from the roads that meet them; 18.1: lights where the route turns said as a turn, a lane beside the road and back left out

# ---------- geometry ----------
def decode(s, p=1e5):
    out, i, lat, lon = [], 0, 0, 0
    while i < len(s):
        vals = []
        for _ in range(2):
            r = sh = 0
            while True:
                b = ord(s[i]) - 63; i += 1
                r |= (b & 31) << sh; sh += 5
                if b < 32: break
            vals.append(~(r >> 1) if r & 1 else r >> 1)
        lat += vals[0]; lon += vals[1]
        out.append((lat / p, lon / p))
    return out

def dist(a, b):
    k = math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot((a[0] - b[0]) * 111320, (a[1] - b[1]) * 111320 * k)

def cum_dist(pts):
    c = [0.0]
    for i in range(1, len(pts)): c.append(c[-1] + dist(pts[i - 1], pts[i]))
    return c

def bearing(a, b):
    la1, la2, dl = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    y = math.sin(dl) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360

def turn(a, b):
    return (b - a + 540) % 360 - 180

def split_route(pts, cum):
    """Cut points (indexes) about every CHUNK_M metres, on a straight stretch (same as the app)."""
    total = cum[-1]
    if total <= CHUNK_M * 1.25: return [0, len(pts) - 1]
    cuts, target = [0], CHUNK_M
    while target < total - CHUNK_M * 0.5:
        i = next((k for k, c in enumerate(cum) if c >= target), len(pts) - 1); pick = i
        k = i
        while k < len(pts) - 1 and cum[k] < target + 1500:
            a = b = k
            while a > 0 and cum[k] - cum[a] < 60: a -= 1
            while b < len(pts) - 1 and cum[b] - cum[k] < 60: b += 1
            if a != k and b != k and abs(turn(bearing(pts[a], pts[k]), bearing(pts[k], pts[b]))) < 8:
                pick = k; break
            k += 1
        if pick <= cuts[-1]: break
        cuts.append(pick); target = cum[pick] + CHUNK_M
    cuts.append(len(pts) - 1)
    return cuts

def seg_len(cum, s, span=60):
    """The longest piece of the timetable line between its points within span metres of s: a line drawn
    stop to stop in long straight pieces can't say which way a corner goes."""
    i, j = max(0, bisect.bisect_left(cum, s - span) - 1), min(len(cum) - 1, bisect.bisect_right(cum, s + span))
    return max((cum[k + 1] - cum[k] for k in range(i, j)), default=0.0)

class Line:
    """A polyline in local metres, to find where a point lies along it."""
    def __init__(self, pts):
        self.lat0 = pts[0][0]; self.k = math.cos(math.radians(self.lat0)) * 111320
        self.xy = [(p[1] * self.k, p[0] * 111320) for p in pts]
        self.cum = cum_dist(pts)
    def locate(self, p, s_min=-1e9, s_max=1e9):
        px, py = p[1] * self.k, p[0] * 111320
        best = (1e18, 0.0)
        lo = max(0, bisect.bisect_left(self.cum, s_min) - 1)
        hi = min(len(self.xy) - 1, bisect.bisect_right(self.cum, s_max) + 1)
        for i in range(lo, hi):
            (ax, ay), (bx, by) = self.xy[i], self.xy[i + 1]
            dx, dy = bx - ax, by - ay; L2 = dx * dx + dy * dy
            t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2)) if L2 else 0.0
            d = math.hypot(px - ax - t * dx, py - ay - t * dy)
            if d < best[0]: best = (d, self.cum[i] + t * (self.cum[i + 1] - self.cum[i]))
        return best      # (distance from the line, position along it)
    def at(self, s):
        s = max(0.0, min(self.cum[-1], s))
        i = max(0, min(len(self.xy) - 2, bisect.bisect_right(self.cum, s) - 1))
        L = self.cum[i + 1] - self.cum[i]; t = (s - self.cum[i]) / L if L else 0.0
        x = self.xy[i][0] + t * (self.xy[i + 1][0] - self.xy[i][0]); y = self.xy[i][1] + t * (self.xy[i + 1][1] - self.xy[i][1])
        return (y / 111320, x / self.k)
    def jog(self, s, span=60):
        """(net turn in degrees, sideways step in metres) of the line from span metres before s to span
        metres after it: a turn that is only a little sideways step (a school drive meeting a street at
        an angle) leaves the bus heading the way it was."""
        a, b, c, d, m = self.at(s - span), self.at(s - 15), self.at(s + 15), self.at(s + span), self.at(s)
        if dist(a, b) < 20 or dist(c, d) < 20: return 180.0, 999.0
        k = math.cos(math.radians(m[0]))
        ax, ay, dx, dy, mx, my = a[1] * 111320 * k, a[0] * 111320, d[1] * 111320 * k, d[0] * 111320, m[1] * 111320 * k, m[0] * 111320
        L = math.hypot(dx - ax, dy - ay) or 1.0
        side = abs((dx - ax) * (my - ay) - (dy - ay) * (mx - ax)) / L
        return turn(bearing(a, b), bearing(c, d)), side
    def turn_at(self, s, span=30):
        """How much the line itself turns at s (degrees), from span metres before to span metres after."""
        a, b, c = self.at(s - span), self.at(s), self.at(s + span)
        if dist(a, b) < 5 or dist(b, c) < 5: return 0.0
        return turn(bearing(a, b), bearing(b, c))

def turnarounds(pts):
    """Places where the route line goes to the end of a road (or into a turning circle) and comes back
    the same way: [(s, half-length of the part driven twice, max 150 m)]. The road map has no turn
    there, so the driver hears nothing unless we add one. Back-and-forth wiggles of the line (two such
    places close together) are left out."""
    line = Line(pts); total = line.cum[-1]; cand = []
    s = 50.0
    while s < total - 50:
        if any(s - L >= 0 and s + L <= total and dist(line.at(s - L), line.at(s + L)) < 12 for L in (25, 40, 60, 80)):
            cand.append(s)
        s += 5
    groups = []
    for x in cand:
        if groups and x - groups[-1][-1] <= 10: groups[-1].append(x)
        else: groups.append([x])
    found = []
    for g in groups:
        c = sum(g) / len(g); L = 0
        for l in range(10, 151, 5):
            if c - l < 0 or c + l > total or dist(line.at(c - l), line.at(c + l)) >= 30: break
            L = l
        found.append((c, L))
    return [(c, L) for c, L in found if L >= 20 and not any(o != c and abs(o - c) < 250 for o, _ in found)]

def heading_near(pts, cum, i, after):
    j = i
    if after:
        while j < len(pts) - 1 and cum[j] - cum[i] < 25: j += 1
    else:
        while j > 0 and cum[i] - cum[j] < 25: j -= 1
    if j == i: return None
    return bearing(pts[i], pts[j]) if after else bearing(pts[j], pts[i])

def track(line, rp, rc):
    """Position along the timetable line of every point of the road-map route, followed step by step,
    so a route that comes back along the same road (a loop into a school and out again) keeps each
    turn in its own place instead of the nearest pass."""
    out, prev_s, prev_rc, lost = [], 0.0, 0.0, False
    for i, p in enumerate(rp):
        step = rc[i] - prev_rc
        d, s = line.locate(p, prev_s - 15, prev_s + step * 1.5 + 30)
        if d > 40:                                  # off the line (side street) or lost: look further ahead
            d2, s2 = line.locate(p, prev_s - 15, prev_s + step * 1.5 + 400)
            if d2 <= 25: d, s = d2, s2
        if d <= 40:
            prev_s, prev_rc = max(prev_s, s) if s >= prev_s - 15 else prev_s, rc[i]
        out.append(prev_s)
    return out

def roundabout_turn(rp, rc, b, e):
    """Turn through a roundabout, from the road before it to the road after it. Measured both close in
    and further out, taking the smaller: close in, the curve of the roundabout itself can add 40 degrees;
    further out, the next corner can."""
    def at(target):
        return rp[min(range(len(rc)), key=lambda k: abs(rc[k] - target))]
    nets = []
    hin, hout = heading_near(rp, rc, b, False), heading_near(rp, rc, e, True)
    if hin is not None and hout is not None: nets.append(turn(hin, hout))
    a1, am, a2 = at(rc[b] - 50), at(rc[b] - 30), at(rc[b] - 10)
    b1, bm, b2 = at(rc[e] + 10), at(rc[e] + 30), at(rc[e] + 50)
    straight = lambda x, y, z: dist(x, y) > 10 and dist(y, z) > 10 and abs(turn(bearing(x, y), bearing(y, z))) < 25
    if straight(a1, am, a2) and straight(b1, bm, b2):      # only where no other corner is that close
        nets.append(turn(bearing(a1, a2), bearing(b1, b2)))
    return min(nets, key=abs) if nets else 0

def merge_tangles(man, pts):
    """Three or more turns within a few metres of each other (a junction of divided roads, or the
    matcher wiggling around a roundabout) can't be said in time and mostly aren't real turns for the
    bus: say them as one, from the way the route enters to the way it leaves."""
    line = Line(pts); out, i = [], 0
    while i < len(man):
        j = i
        while j + 1 < len(man) and man[j + 1][0] - man[j][0] <= 25: j += 1
        g = man[i:j + 1]
        if len(g) < 3 or any(m[1] == "u" and "roundabout" not in m[2] for m in g) or \
                any(m[2] == "turn around and come back" for m in g):
            out += g; i = j + 1; continue
        a, b = g[0][0], g[-1][0]
        h1, h2 = bearing(line.at(a - 40), line.at(a - 10)), bearing(line.at(b + 10), line.at(b + 40))
        net = turn(h1, h2)
        name = next((mm.group(1) for m in reversed(g) for mm in [re.search(r"(?:onto|to stay on|to take) (.+)$", m[2])] if mm), "")
        onto = f" onto {name}" if name else ""
        if any("roundabout" in m[2] for m in g):
            text, dr = roundabout_text(net, None, name)
        elif abs(net) < 30: text, dr = "go straight" + onto, "s"
        elif abs(net) < 150: text, dr = f"turn {'right' if net > 0 else 'left'}" + onto, "r" if net > 0 else "l"
        else: text, dr = "make a U-turn" + onto, "u"
        out.append([a, dr, text]); MERGED[0] += 1
        i = j + 1
    return out
MERGED = [0]
SPURRBT = [0]
RBTARMS = [0]   # roundabouts said for the road after a side-street detour of the matcher

NAMELESS_RE = re.compile(r"^(turn|bear|keep) (left|right)$")

ONTO_RE = re.compile(r"^(turn|bear|keep|make a sharp) (left|right) onto (.+)$")
ROAD_RE = re.compile(r"\b(?:onto|to stay on|continue on|on) (.+?)\.?$")

def road_key(name):
    """The names of a road, without route numbers ("A28/Pennant Hills Road" and "Pacific Highway/A28" are
    different roads that share the A28 number, 590 at Wahroonga), unless the road has only its number."""
    parts = [x.strip().lower() for x in (name or "").split("/") if x.strip()]
    names = {x for x in parts if not re.fullmatch(r"[a-z]{0,2}\d+[a-z]?", x)}
    return names or set(parts)

def bay_back(out, line, s, lim=30):
    """Where a turn back onto the road the bus is already on is left out: the nameless turns just before it,
    within 300 m, where the route goes on the same way over them all (into a bus bay and back out onto the
    same road: 637 past the Oakhill College stop, Castle Hill, "turn left", "turn right", "turn left onto Old
    Northern Road", where the first "turn left" was said on its own). A bay left onto another road (604 out
    of the same bay onto Old Castle Hill Road) has no turn back onto the same road, so is left as it is."""
    while out and (NAMELESS_RE.match(out[-1][2]) or out[-1][2] == "go straight") and s - out[-1][0] <= 300:
        s1 = out[-1][0]
        if abs(turn(bearing(line.at(s1 - 60), line.at(s1 - 20)), bearing(line.at(s + 20), line.at(s + 60)))) >= lim: break
        out.pop(); SAMEROAD[0] += 1

def bay_drop(out, line, s, lim=30):
    """How many entries bay_back would leave (without changing out)."""
    o = list(out); bay_back(o, line, s, lim); SAMEROAD[0] -= len(out) - len(o); return len(o)

def same_road(man, line, start=None):
    """"Turn left onto Old Northern Road" while the bus is already on Old Northern Road (3576 at Glenorie:
    the matcher ran along a service lane beside the road, named the same, and back out): where the route
    line goes on the way it was, nothing is said; where it really turns, "turn left to stay on ...".
    "Go straight onto Old Northern Road" on Old Northern Road (3577 at Dural, after a bare "go straight"
    where the road's two carriageways part): neither is said."""
    cur, out, before = road_key(start), [], set()
    for s, dr, text in man:
        mm = ONTO_RE.match(text)
        # a nameless turn and, within 400 m, a turn back onto the road the bus was on, where the route line
        # makes no corner at the first and goes on much the same way over both (3577 at Dural: "turn left",
        # "turn left onto Old Northern Road", the matcher running along a lane beside the road): neither
        if mm and out and before and road_key(mm.group(3)) & before and NAMELESS_RE.match(out[-1][2]) \
                and s - out[-1][0] <= 400 and abs(line.turn_at(out[-1][0], 30)) < 20:
            s1 = out[-1][0]
            net = turn(bearing(line.at(s1 - 60), line.at(s1 - 20)), bearing(line.at(s + 20), line.at(s + 60)))
            if abs(net) < 45:
                out.pop(); cur = before; SAMEROAD[0] += 2
                # into a bus bay and out: "turn left", "turn right", "turn left onto Old Northern Road", all
                # within a few metres of the road (637 at the Oakhill College stop, Castle Hill: the first
                # "turn left" was said on its own). The nameless turns before it go with it.
                bay_back(out, line, s)
                continue
        ms = re.match(r"^(go straight|continue) onto (.+?)\.?$", text)
        if mm and cur and road_key(mm.group(3)) & cur:
            net, side = line.jog(s)
            if abs(net) < 30 and side < 40:
                SAMEROAD[0] += 1; bay_back(out, line, s); continue
            text = f"{mm.group(1)} {mm.group(2)} to stay on {mm.group(3)}"; SAMEROAD[1] += 1
        elif ms and not cur and before and road_key(ms.group(2)) & before and out and NAMELESS_RE.match(out[-1][2]) \
                and s - out[-1][0] <= 400 and len(out) != bay_drop(out, line, s, 45):
            # a nameless turn off the road and "go straight onto" it again, the route going on the same way over
            # both (603 into Castle Hill: the matcher ran along a short lane beside Old Northern Road, "turn
            # left", "go straight onto Old Northern Road", said "turn left onto Old Northern Road"): neither
            print(f"LANEBACK {s/1000:.2f} km {out[-1][2]} + {text} ({line.at(s)[0]:.5f},{line.at(s)[1]:.5f})")
            bay_back(out, line, s, 45); cur = before; SAMEROAD[0] += 1; continue
        elif ms and cur and road_key(ms.group(2)) & cur:          # never of use, whichever way the road curves
            # and a bare "go straight" just before it, along the same road, goes with it
            if out and out[-1][2] == "go straight" and s - out[-1][0] <= 400: out.pop()
            # and nameless turns just before it that come back onto the same road going the same way: into a
            # bus bay and back out ("turn left", then "go straight onto Old Northern Road" on Old Northern
            # Road: 637 past the Oakhill College stop, Castle Hill, where "turn left" was said on its own)
            bay_back(out, line, s)
            SAMEROAD[0] += 1; continue
        mr = ROAD_RE.search(text)
        if mr: cur = road_key(mr.group(1))
        elif NAMELESS_RE.match(text):
            if cur: before = cur
            cur = set()
        if mr: before = set()
        out.append([s, dr, text])
    return out
SAMEROAD = [0, 0]

SIDE_RE = re.compile(r"^(turn|bear|keep|make a sharp) (left|right)\b")

def collapse_links(man, line, start=None):
    """One turn said as several: the matcher goes through a turning lane or slip lane drawn on the map as
    its own short road with no name, so "turn right" and 80 m on "turn right onto Galston Road" (3576 at
    Round Corner, where the right-turn lane is drawn), or "bear left", "turn left onto Old Northern Road"
    (the road the bus is on) and "turn left onto Cairnes Road" (Glenorie). Where every step but the last
    is nameless or back onto the road the bus is on, all turn the same way within 150 m, and the route
    line turns that way less than 150 degrees in all, it is said once: "turn right onto Galston Road"."""
    out, cur, i = [], road_key(start), 0
    while i < len(man):
        s0, dr0, t0 = man[i]
        m0 = SIDE_RE.match(t0)
        if m0 and (NAMELESS_RE.match(t0) or (ONTO_RE.match(t0) and road_key(ONTO_RE.match(t0).group(3)) & cur)):
            side, j = m0.group(2), i + 1
            while j < len(man) and man[j][0] - s0 <= 150:
                mj = SIDE_RE.match(man[j][2])
                if not mj or mj.group(2) != side: j = len(man); break
                oj = ONTO_RE.match(man[j][2])
                if oj and not road_key(oj.group(3)) & cur: break          # the road the turn ends on
                if not (NAMELESS_RE.match(man[j][2]) or oj): j = len(man); break
                j += 1
            if j < len(man) and man[j][0] - s0 <= 150:
                s1 = man[j][0]
                net = turn(bearing(line.at(s0 - 60), line.at(s0 - 20)), bearing(line.at(s1 + 20), line.at(s1 + 60)))
                if abs(net) < 150 and (abs(net) < 20 or (net > 0) == (side == "right") or seg_len(line.cum, s0) > 40):
                    name = ONTO_RE.match(man[j][2]).group(3)
                    out.append([s0, side[0], f"turn {side} onto {name}"]); cur = road_key(name)
                    LINKS[0] += j - i; i = j + 1; continue
        mr = ROAD_RE.search(t0)
        if mr: cur = road_key(mr.group(1))
        out.append(man[i]); i += 1
    return out
LINKS = [0]

MOTORWAY_RE = re.compile(r"\b(Motorway|Freeway|Expressway|Tollway|Distributor|Tunnel)\b|^M\d+\b", re.I)
KEEP_MW_RE = re.compile(r"^keep (left|right) (to stay on|to take|onto) (.+)$", re.I)
MWKEEPS = [0]              # "keep left/right" where motorways split, said without the side (for the log)

def motorway_keeps(man):
    """Where motorways split, "keep right to take Gore Hill Freeway" makes a driver move across, while buses
    there often keep to a bus lane on the left of that branch (642X out of the Lane Cove Tunnel, 652X onto the
    Warringah Freeway). There only the road is said: "stay on M1", "continue onto Gore Hill Freeway".
    Exits and ramps ("keep left to take the exit", "... the ramp", "... toward ...") still say the side."""
    out = []
    for m in man:
        mm = KEEP_MW_RE.match(m[2])
        road = re.split(r" toward ", mm.group(3))[0] if mm else ""
        if mm and "," not in mm.group(3) and not re.search(r"\b(exit|ramp|onramp|offramp)\b", road, re.I) \
                and any(MOTORWAY_RE.search(n.strip()) for n in road.split("/")):
            m = [m[0], "s", ("stay on " if mm.group(2).lower() == "to stay on" else "continue onto ") + mm.group(3)] + list(m[3:])
            MWKEEPS[0] += 1
        out.append(m)
    return out

STRAIGHT_DEG = 12          # the bus's way bends less than this: a "keep left/right" there is said as the road alone
STRAIGHTKEEPS = []         # "keep left/right" said as the road alone where the bus goes straight on (for the log)

def straight_keeps(man, pts):
    """"Keep left to stay on Pennant Hills Road" where the bus goes straight on and the road map only has the
    road splitting off ways on both sides (625 at James Ruse Drive: exits to James Ruse Drive peel off left
    and right, the bus keeps straight on): the side makes a driver look for a fork that isn't there. Said
    as the road alone: "stay on Pennant Hills Road", "continue onto ...". Exits and ramps ("keep left to
    take the exit", "... the ramp", "... toward ...") and forks the bus bends into still say the side."""
    line = Line(pts); out = []
    for m in man:
        mm = KEEP_MW_RE.match(m[2])
        road = re.split(r" toward ", mm.group(3))[0] if mm else ""
        if mm and "," not in mm.group(3) and not re.search(r"\b(exit|ramp|onramp|offramp)\b", road, re.I) \
                and max(abs(line.turn_at(m[0], 20)), abs(line.turn_at(m[0], 40))) < STRAIGHT_DEG:
            text = ("stay on " if mm.group(2).lower() == "to stay on" else "continue onto ") + mm.group(3)
            p0 = line.at(m[0]); STRAIGHTKEEPS.append(f"{p0[0]:.5f},{p0[1]:.5f} {m[2]} -> {text}")
            m = [m[0], "s", text] + list(m[3:])
        out.append(m)
    return out

def tidy_final(man, pts, start=None):
    """Clean-ups found by the automatic check of all the directions (scripts/audit_guide.py):
    - "go all the way around, first exit": a turning circle at the end of a road; the exit adds nothing
    - two directions under 25 m apart saying the same turn (one without the road name, or two
      "go straight"s as the road changes name twice): only one is said
    - "turn right to take the ramp" where the route hardly bends: "keep right to take the ramp" """
    line = Line(pts); out = []
    man = drop_spurs(man, line)
    man = drop_lane_keeps(man, line)
    for k, m in enumerate(man):
        s, dr, text = m[0], m[1], m[2]
        # "turn left" where the route line plainly turns right (or the other way round), on a line drawn
        # closely enough to tell, and no other direction near to make it a pair of turns: the bus goes the
        # way of the line, so the turn is said that way
        mm = re.match(r"^turn (left|right)\b", text)
        # Not in the first 60 m: a route line often starts at the stop pole with a short stub drawn back
        # from it, which looks like a sharp turn (2121 leaving the Lake Haven bus interchange: "turn right
        # to stay on Lake Haven Shopping Bus Interchange" was said "turn left")
        if mm and s >= 60 and seg_len(line.cum, s) <= 40 and not any(0 < abs(x[0] - s) <= 60 for x in man):
            b1, b2 = line.turn_at(s, 30), line.turn_at(s, 60)
            if b1 * b2 > 0 and 45 <= min(abs(b1), abs(b2)) and max(abs(b1), abs(b2)) <= 160 and (b1 > 0) != (mm.group(1) == "right"):
                side = "right" if b1 > 0 else "left"
                p0 = line.at(s); FLIPS.append(f"{p0[0]:.5f},{p0[1]:.5f} {text} -> {side} (line {round(b1)}/{round(b2)})")
                text = re.sub(r"^turn (left|right)", f"turn {side}", text); dr = side[0]; FLIPPED[0] += 1
        # a bare "go straight" between two turns close on either side, where the line is too coarse to tell
        # (4611 at Campbell Street: round a loop and back out): it says nothing useful and may be a corner
        if text == "go straight" and any(0 < s - x[0] <= 120 for x in man) and any(0 < x[0] - s <= 120 for x in man):
            TIDIED[0] += 1; continue
        text = re.sub(r"^(at the roundabout, go all the way around), (first|second) exit", r"\1", text)
        # "bear left onto Pacific Highway. Continue on Pacific Highway." (590 at Hornsby): the second half
        # only says the road again
        mc = re.search(r"\bonto (.+?)\. continue on (.+?)\.?$", text, re.I)
        if mc and {x.strip().lower() for x in mc.group(2).split('/')} <= {x.strip().lower() for x in mc.group(1).split('/')} | road_key(mc.group(1)): text = text[:mc.start(2) - len(". continue on ")].rstrip(".")
        mm = re.match(r"^turn (left|right) (to take .*ramp.*)$", text)
        if mm and max(abs(line.turn_at(s, 20)), abs(line.turn_at(s, 40))) < 25: text = f"keep {mm.group(1)} {mm.group(2)}"
        m = [s, dr, text]
        # two pieces of the route matched separately can each put a turn at the place where they meet,
        # one left and one right (Morayfield 651: "turn right to stay on James Street" and "turn left onto
        # Beerburrum Road" at the same spot): keep the one the route line agrees with
        if out and s - out[-1][0] < 10 and {out[-1][1], dr} == {"l", "r"}:
            net = line.turn_at(s, 40)
            if abs(net) >= 30:
                if (net > 0) == (dr == "r"): out[-1] = m
                TIDIED[0] += 1; continue
        if out and s - out[-1][0] < 25:
            p = out[-1]
            same_way = p[1] == dr or NAMELESS_RE.match(p[2]) and NAMELESS_RE.match(text) and p[2].split()[1] == text.split()[1]
            if same_way and NAMELESS_RE.match(text): TIDIED[0] += 1; continue                 # keep the one with the name
            if same_way and NAMELESS_RE.match(p[2]): out[-1] = m; TIDIED[0] += 1; continue
            if p[2].startswith("go straight") and text.startswith("go straight"): out[-1] = m; TIDIED[0] += 1; continue
        out.append(m)
    return same_road(collapse_links(out, line, start), line, start)
TIDIED = [0]
FLIPPED = [0]
LANES = [0]
FLIPS = []               # turns said the other way round because the route line turns that way (for the log)

KEEP_GAP = 150           # a "keep left/right to stay on" this close before a real turn is left out

def drop_lane_keeps(man, line):
    """"Keep left/right to stay on X" or "keep left/right to take Y" just before a real turn: the road map saying
    which way past a lane or slip road that splits off, where the bus turns at the junction just after anyway
    (660 on Showground Road: "keep right to stay on Showground Road, then turn left onto Pennant Street"; 600 at
    Castle Hill: "keep right to stay on Terminus Street, then keep right to take Cecil Avenue", then "turn left
    onto Old Northern Road", on a road with no other way to go). It only muddles the turn, so only the turn is
    said. Chains of such keeps go too. Motorway exits and ramps ("keep left to take exit 12") stay."""
    keep_re = re.compile(r"^keep (left|right) to (stay on|take) ", re.I)
    road_re = re.compile(r"\b(exit|toward|motorway|freeway|highway|tollway|tunnel|bridge|M\d+)\b|ramp\b|slip ?(lane|road)", re.I)   # (offramp, onramp too)
    out, nxt = [], None                  # going backwards: nxt = the next maneuver that is kept
    for i in range(len(man) - 1, -1, -1):
        m = man[i]
        nx = man[i + 1] if i + 1 < len(man) else None
        km, tm = keep_re.match(m[2]), re.match(r"^(turn|bear) (left|right)\b", nxt[2], re.I) if nxt else None
        # a keep to the other side than the turn just after is the most misleading (660 on Hawkesbury Road:
        # "keep right to stay on Hawkesbury Road", then 180 m on "turn left onto Alexandra Avenue"): further room
        gap = KEEP_GAP_OPP if (km and tm and km.group(1).lower() != tm.group(2).lower() and km.group(2).lower() == "stay on") else KEEP_GAP
        if (nx and nxt and km and not road_re.search(m[2]) and 0 <= nx[0] - m[0] <= gap
                and 0 <= nxt[0] - m[0] <= KEEP_CHAIN and tm):
            # (not before a sharp turn: keeping one side there can be how the bus gets round to it)
            p0 = line.at(m[0]); KEEPDROPS.append(f"{p0[0]:.5f},{p0[1]:.5f} {m[2]} -> {nxt[2]} ({round(nxt[0] - m[0])} m)")
            continue
        out.append(m); nxt = m
    return out[::-1]
KEEP_GAP_OPP = 250       # metres: the same, for a keep to the other side than that turn
KEEP_CHAIN = 300         # metres: keeps in a row before a turn, all within this distance of it
KEEPDROPS = []           # "keep ... to stay on" left out before a turn (for the log)

def drop_spurs(man, line):
    """The matcher going a few metres into a side street and turning back out ("turn left onto Amber Way",
    "make a right U-turn to stay on Amber Way", "turn left onto Reservoir Road", all within 40 m), where
    the route line just turns the corner: said as the one turn the line makes, onto the road after."""
    out, i = [], 0
    while i < len(man):
        if i + 2 < len(man) and "u-turn" in man[i + 1][2].lower() and man[i + 2][0] - man[i][0] <= 50 \
                and re.match(r"^(turn|bear|make a sharp) (left|right)", man[i][2]) and re.match(r"^(turn|bear) (left|right)", man[i + 2][2]):
            s0 = man[i][0]; b = line.turn_at(s0 + 10, 40)
            if abs(b) < 150:                    # the line itself doesn't turn back there
                onto = re.search(r"\b(onto|to stay on|to take) (.+)$", man[i + 2][2])
                side = "right" if b > 0 else "left"
                txt = (f"turn {side}" if abs(b) >= 30 else "go straight") + (f" onto {onto.group(2)}" if onto else "")
                out.append([s0, side[0] if abs(b) >= 30 else "s", txt]); SPURS2[0] += 1; i += 3; continue
        out.append(man[i]); i += 1
    return out
SPURS2 = [0]
RBTFIX = [0]

LEAN = 20

def roundabout_text(net, exit_n, name="", same=False):
    a = abs(net); ex = f", {ORDINAL[exit_n - 1]} exit" if exit_n and 0 < exit_n <= len(ORDINAL) else ""
    onto = f" onto {name}" if name and not (same and (a <= 40 or a >= 140)) else ""
    # the first exit leaning left is a left turn, the third or later leaning right a right turn (same as
    # the app: 652X from Shepherds Drive onto New Line Road, first exit 37 degrees left, said "go straight")
    lean = (exit_n == 1 and net < -LEAN) or (exit_n is not None and exit_n >= 3 and net > LEAN)
    if a <= 40 and not lean: return f"at the roundabout, go straight ahead{ex}{onto}", "s"
    if a < 140: return f"at the roundabout, turn {'right' if net > 0 else 'left'}{ex}{onto}", "r" if net > 0 else "l"
    return f"at the roundabout, go all the way around{ex}{onto}", "u"

def rbt_fits(dr, n):
    """Whether a turn through a roundabout fits its exit number (Australia: round clockwise, so left
    is the first exit, straight on the second, right the third, mostly)."""
    return not ((dr == "r" and (n == 1 or n >= 5)) or (dr == "l" and n >= 3) or (dr == "s" and n >= 4))

def rbt_arms(rp, rc, b, e):
    """The way the bus goes through a roundabout, from the roads that meet it (the road map's own edges
    around it): the road in, the road out and the others, each by its heading 25 m out from the middle.
    Returns ("s"/"l"/"r", turn, [other roads' turns], middle) or None where the roads can't be told apart
    or the turn is neither plainly straight on nor plainly a turn."""
    def at(t): return rp[min(range(len(rc)), key=lambda k: abs(rc[k] - t))]
    mid = rp[(b + e) // 2] if e > b else rp[b]
    try:
        j = ACTOR.locate(json.dumps({"locations": [{"lat": mid[0], "lon": mid[1], "radius": 70}], "costing": "bus", "verbose": True}))
        j = json.loads(j) if isinstance(j, str) else j
    except Exception:                                          # noqa: BLE001
        return None
    E = (j[0].get("edges") or []) if j else []
    ring = [p for x in E if (x.get("edge") or {}).get("round_about") for p in decode(x["edge_info"]["shape"], 1e6)]
    if len(ring) < 3: return None
    c = (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
    R = sum(dist(c, p) for p in ring) / len(ring)
    if R > 60: return None
    arms = []
    for x in E:
        ed = x.get("edge") or {}; cl = ed.get("classification") or {}
        if ed.get("round_about") or cl.get("use") not in ("road", "ramp", "turn_channel", "bus", "busway") or \
                cl.get("classification") == "service_other": continue
        sh = decode(x["edge_info"]["shape"], 1e6)
        if len(sh) < 2: continue
        if dist(c, sh[-1]) < dist(c, sh[0]): sh = sh[::-1]
        if dist(c, sh[0]) > R + 12: continue
        far = next((p for p in sh if dist(sh[0], p) >= 25), sh[-1])
        if dist(c, far) < R + 5: continue
        h = bearing(c, far)
        if all(abs(turn(h, a)) > 30 for a in arms): arms.append(h)   # a road's two halves around its island: one road
    if len(arms) < 2: return None
    pin, pout = at(rc[b] - 30), at(rc[e] + 30)
    ain = min(arms, key=lambda a: abs(turn(a, bearing(c, pin))))
    aout = min(arms, key=lambda a: abs(turn(a, bearing(c, pout))))
    if ain == aout or abs(turn(ain, bearing(c, pin))) > 35 or abs(turn(aout, bearing(c, pout))) > 35: return None
    hin = (ain + 180) % 360
    net = round(turn(hin, aout))
    others = [round(turn(hin, a)) for a in arms if a not in (ain, aout)]
    # only where the roads leave no doubt: straight on within 30 degrees with no road straighter, a turn
    # from 60 degrees; in between, the turn as measured on the route stays
    straighter = any(abs(t) + 15 <= abs(net) for t in others)
    if abs(net) <= 30 and not straighter: return "s", net, others, c
    if 60 <= abs(net) < 140: return ("r" if net > 0 else "l"), net, others, c
    return None

def roundabout_exit_name(raw, k):
    """The road the bus leaves a roundabout onto (from "...take the 2nd exit onto Smith Street", or the
    "exit the roundabout" step after it), and whether it is the road the bus came in on (then the name
    is left out going straight on or all the way around: it adds nothing there)."""
    m = raw[k]
    mm = re.search(r"\bonto (.+?)\.?$", m.get("instruction") or "")
    name = mm.group(1) if mm else ""
    if not name:
        nxt = next((x for x in raw[k + 1:k + 3] if x.get("type") == 27), None)
        if nxt and nxt.get("street_names"): name = nxt["street_names"][0]
    if not name: return "", False
    before = []
    if k > 0:                    # the road before: its names, or "...onto/on Hannah Street" in the step before
        p = raw[k - 1]; before = list(p.get("street_names") or [])
        mb = re.search(r"\b(?:onto|on) (.+?)\.?$", p.get("instruction") or "")
        if mb: before += mb.group(1).split("/")
    before = [b.strip().lower() for b in before]
    return name, any(n.strip().lower() in before for n in name.split("/"))

# ---------- matching ----------
ACTOR = None
def init_worker(cfg):
    global ACTOR
    from valhalla import Actor
    ACTOR = Actor(cfg)

LOOSE_M = 40              # ... and kept within this of the timetable line
LOOSE = {"ignore_access": True, "ignore_oneways": True, "ignore_restrictions": True, "ignore_closures": True}

def match_piece(piece, radius=30, fill=False, loose=False):
    shape, last = [], None
    for k, p in enumerate(piece):
        if last is None or k == len(piece) - 1 or dist(last, p) >= 3:
            if last is not None and fill:  # country timetables have points kilometres apart: the matcher gives up past
                n = int(dist(last, p) // 150)      # 2 km between points, so fill in a point every 150 m or so
                for j in range(1, n + 1):
                    t = j / (n + 1)
                    shape.append({"lat": round(last[0] + t * (p[0] - last[0]), 6), "lon": round(last[1] + t * (p[1] - last[1]), 6)})
            shape.append({"lat": round(p[0], 6), "lon": round(p[1], 6)}); last = p
    req = {"shape": shape, "costing": "bus", "shape_match": "map_snap",
           "costing_options": {"bus": {"height": 3.5, "width": 2.55, **(LOOSE if loose else {})}},
           "trace_options": {"search_radius": radius, **({"breakage_distance": 4000} if fill else {})}, "directions_options": {"units": "kilometers", "language": "en-US"}}
    r = ACTOR.trace_route(json.dumps(req))
    j = json.loads(r) if isinstance(r, str) else r
    legs = (j.get("trip") or {}).get("legs") or []
    if not legs: raise ValueError("empty answer")
    pts, raw = [], []
    for leg in legs:
        off = len(pts)
        pts += decode(leg["shape"], 1e6)
        for m in leg.get("maneuvers", []):
            raw.append(dict(m, b=m["begin_shape_index"] + off, e=m.get("end_shape_index", m["begin_shape_index"]) + off))
    return pts, raw

FORK_DEG = 40              # a fork: both ways within this of straight on ...
FORK_APART = 12            # ... and at least this far apart
FORK_USES = {"road", "ramp", "turn_channel", "bus", "busway", "service_road", None}

FORK_ERR = [0]
RENAMED_FORKS = []          # forks said because a big road splits where it changes its name (for the log)
EXIT_USES = {"road", "ramp", "bus", "busway", "service_road", None}

def along_rp(tp, rp, ahead=400, close=60):
    """Where along rp each point of the matched path tp is: the nearest rp point a little ahead of the last
    one, not the nearest anywhere. A route that passes the same corner twice (635 at New Line Road: right
    into James Henty Drive, round the roundabout and back, straight across into David Road) had the
    lights' "go straight" put at the first pass, beside the right turn, and dropped. Returns a function of a
    tp index."""
    rc = cum_dist(rp); at, j = [], 0
    for p in tp:
        best, bd, i = j, dist(rp[j], p), j
        while i + 1 < len(rp) and rc[i + 1] - rc[j] <= ahead:
            i += 1; d = dist(rp[i], p)
            if d < bd: best, bd = i, d
        if bd > close:                 # lost the way (a gap in the matched path): the nearest from here on
            i2 = min(range(j, len(rp)), key=lambda i: dist(rp[i], p))
            if dist(rp[i2], p) < bd: best = i2
        j = best; at.append(best)
    return lambda t: at[max(0, min(t, len(at) - 1))]

def fork_turns(rp, loose=False, debug=False):
    """Forks the road map's directions leave out: where the road splits into two ways that both carry
    on more or less straight, and the bus takes one of them, with no turn said there because both have
    the same name (604 leaving the Excelsior Avenue roundabout onto the left-hand branch). Returns
    [(index in rp, "l"/"r", text)]."""
    shape, last = [], None
    for k, p in enumerate(rp):
        if last is None or k == len(rp) - 1 or dist(last, p) >= 2:
            shape.append({"lat": round(p[0], 6), "lon": round(p[1], 6)}); last = p
    req = {"shape": shape, "costing": "bus", "shape_match": "edge_walk",
           "costing_options": {"bus": {"height": 3.5, "width": 2.55, **(LOOSE if loose else {})}},
           "trace_options": {"search_radius": 10},
           "filters": {"action": "include", "attributes": [
               "edge.names", "edge.use", "edge.roundabout", "edge.road_class", "edge.begin_heading", "edge.end_heading",
               "edge.begin_shape_index", "edge.end_shape_index", "edge.length", "node.intersecting_edge.begin_heading",
               "node.intersecting_edge.driveability", "node.intersecting_edge.use", "node.intersecting_edge.road_class",
               "node.traffic_signal", "edge.traffic_signal", "shape"]}}
    try:
        try: j = ACTOR.trace_attributes(json.dumps(req))       # the matched path itself, edge by edge
        except Exception:                                      # noqa: BLE001
            req["shape_match"] = "map_snap"; req["trace_options"] = {"search_radius": 30}
            j = ACTOR.trace_attributes(json.dumps(req))
        j = json.loads(j) if isinstance(j, str) else j
    except Exception as ex:    # noqa: BLE001 - no fork turns rather than no guidance
        if debug or FORK_ERR[0] < 3: FORK_ERR[0] += 1; print(f"fork check failed: {str(ex)[:200]}", flush=True)
        return [], []
    edges = j.get("edges") or []
    tp = decode(j["shape"], 1e6) if j.get("shape") else []
    if len(edges) < 2 or not tp: return [], []
    rpi = along_rp(tp, rp)
    # roundabout exits, counted the way a driver sees them: the roads leaving the roundabout before the
    # bus's own exit (the road map's own count can take in driveways and service lanes: 603 at Perfection
    # Avenue and Merriville Road, said "fifth exit" for the third)
    rbts, k = [], 0
    while k < len(edges):
        if not edges[k].get("roundabout"): k += 1; continue
        j = k
        while j + 1 < len(edges) and edges[j + 1].get("roundabout"): j += 1
        if j + 1 < len(edges):            # the bus leaves the roundabout on edges[j + 1]
            n, seen, last_h, arms = 0, [], None, []
            for e in edges[k:j]:
                xs = (e.get("end_node") or {}).get("intersecting_edges") or []
                seen.append([(x.get("begin_heading"), x.get("driveability"), x.get("use"), x.get("road_class")) for x in xs])
                hs = [x["begin_heading"] for x in xs if x.get("driveability") in ("forward", "both")
                      and x.get("use") in EXIT_USES and "begin_heading" in x]
                if not hs: continue
                # one road can meet the roundabout as two ways side by side (its two halves around a
                # splitter island): leaving the same way, they are one exit (603 at Merriville Road)
                if last_h is None or all(abs((h - last_h + 540) % 360 - 180) > 45 for h in hs): n += 1; arms.append(hs[0])
                last_h = hs[0]
            # the matched path going right round and past where it came in (Newcastle 1501 at Railway
            # Street, "seventh exit" for the third): count from the last time round only
            uniq = []
            for h in arms:
                if any(abs((h - u + 540) % 360 - 180) <= 30 for u in uniq): break
                uniq.append(h)
            if len(uniq) < len(arms): n = n % len(uniq) if n % len(uniq) else len(uniq)
            q = tp[min(edges[j].get("end_shape_index", 0), len(tp) - 1)]
            bi = rpi(min(edges[j].get("end_shape_index", 0), len(tp) - 1))
            # the turn from the road before the roundabout to the road after it, by the roads' own headings
            ein, eout = (edges[k - 1].get("end_heading") if k > 0 else None), edges[j + 1].get("begin_heading")
            rbts.append((bi, n + 1, turn(ein, eout) if ein is not None and eout is not None else None))
            if debug: print("RBT " + json.dumps({"at": [round(q[0], 5), round(q[1], 5)], "exit": n + 1, "nodes": seen}), flush=True)
        k = j + 1
    out = []
    ang = lambda a: (a + 540) % 360 - 180
    km_at = 0.0
    for k in range(len(edges) - 1):
        e, f = edges[k], edges[k + 1]
        km_at += e.get("length", 0) or 0
        if debug and "end_heading" in e and "begin_heading" in f:
            xs = [(x.get("begin_heading"), x.get("use"), x.get("road_class"), x.get("driveability"))
                  for x in ((e.get("end_node") or {}).get("intersecting_edges") or [])]
            if xs: print(f"EDGE {km_at:.3f} {e.get('names')} {e.get('use')} -> {f.get('names')} {f.get('use')} "
                          f"turn {round(ang(f['begin_heading'] - e['end_heading']))} others {[(round(ang(h - e['end_heading'])) if h is not None else None, u, rc, dv) for h, u, rc, dv in xs]}", flush=True)
        if "end_heading" not in e or "begin_heading" not in f or e.get("roundabout") or f.get("roundabout"): continue
        hin, hout = e["end_heading"], f["begin_heading"]
        d_o = ang(hout - hin)
        lane = lane_exit(edges, k, d_o)
        if lane:
            name, entry = lane
            q = tp[min(e.get("end_shape_index", 0), len(tp) - 1)]
            bi = rpi(min(e.get("end_shape_index", 0), len(tp) - 1))
            side = "left" if d_o < 0 else "right"
            ei = None
            if entry is not None:
                q2 = tp[min(edges[entry].get("begin_shape_index", 0), len(tp) - 1)]
                ei = rpi(min(edges[entry].get("begin_shape_index", 0), len(tp) - 1))
            LANE_EXITS.append(f"{rp[bi][0]:.5f},{rp[bi][1]:.5f} turn {side} onto {name} (out of a service lane of the same name, {round(d_o)} deg)")
            out.append((bi, side[0], f"turn {side} onto {name}", round(d_o), None, ei, name))
            continue
        if abs(d_o) > FORK_DEG + 5: continue
        others = [x for x in ((e.get("end_node") or {}).get("intersecting_edges") or [])
                  if x.get("driveability") in ("forward", "both") and x.get("use") in FORK_USES and "begin_heading" in x]
        for x in others:
            d_x = ang(x["begin_heading"] - hin)
            if abs(d_x - d_o) < FORK_APART: continue
            # a Y: the road splits both ways, the bus bearing off one side and the other way bearing off
            # the other side about as much, with the bus's way keeping the same name (604 off the
            # Excelsior Avenue roundabout: left branch 38 deg left, the other way 52 deg right)
            fname = (f.get("names") or [""])[0]
            y = (d_o * d_x < 0 and 15 <= abs(d_o) <= FORK_DEG + 5 and abs(d_x) <= 60
                 and abs(abs(d_x) - abs(d_o)) <= 20 and x.get("use") == "road"
                 and fname and fname in (e.get("names") or []))
            renamed = None
            if not y:
                if abs(d_x) > FORK_DEG or abs(d_o) > FORK_DEG: continue
                # only where the other way is as straight on as the bus's (or more): the way a driver who
                # doesn't know the route would carry on. A side road branching off a road that carries on
                # straight is no fork to say ...
                if abs(d_x) > abs(d_o) + 5:
                    # ... except where a big road splits just where it changes its name, an exit ramp
                    # peeling off one side and the bus carrying on onto the newly named road on the other
                    # (642X at the south end of the Harbour Bridge: Bradfield Highway becomes the Western
                    # Distributor and the Clarence Street ramp peels off left; the bus keeps right, and
                    # nothing was said). Said as "keep right onto Western Distributor".
                    renamed = renamed_here(edges, k, f) if (
                        abs(d_o) <= 15 and abs(d_x) <= 25 and x.get("use") == "ramp"
                        and e.get("road_class") in BIG_ROADS) else None
                    if not renamed: continue
            # the bus takes the more-left way: keep left; the more-right: keep right
            dr = "l" if d_o < d_x else "r"
            name = (f.get("names") or [""])[0]
            stay = name and name in (e.get("names") or [])
            if renamed: name, stay = renamed, False
            if stay:
                # the road the bus is on soon after, where the road map changes its name with no direction
                # (590 at Wahroonga: "keep right to stay on Pacific Highway" was said where the bus keeps right
                # onto Pennant Hills Road, the two sharing the A28 number)
                nxt = later_name(edges, k + 1, e.get("names") or [])
                if debug: print("FORKNAMES " + json.dumps([(g.get("names"), round(g.get("length", 0) or 0, 3)) for g in edges[k + 1:k + 10]]) + f" -> {nxt}", flush=True)
                if nxt: name, stay = nxt, False
            side = "left" if dr == "l" else "right"
            text = f"keep {side} to stay on {name}" if stay else f"keep {side} onto {name}" if name else f"keep {side}"
            # where in rp: the end of edge e, found as the nearest rp point to that shape point
            q = tp[min(e.get("end_shape_index", 0), len(tp) - 1)]
            bi = rpi(min(e.get("end_shape_index", 0), len(tp) - 1))
            if renamed: RENAMED_FORKS.append(f"{rp[bi][0]:.5f},{rp[bi][1]:.5f} {text} (bus {round(d_o)}, other way {round(d_x)})")
            out.append((bi, dr, text, round(d_o), round(d_x), None, None)); break
    out += light_straights(edges, tp, rp, rpi, debug)
    return out, rbts

ROAD_RANK = {"motorway": 0, "trunk": 1, "primary": 2, "secondary": 3, "tertiary": 4, "unclassified": 5, "residential": 6}
SIGNALS = []               # "go straight" said at traffic lights (for the log)
LIGHTTURNS = []            # lights where the road pieces meet straight but the route turns (for the log)

def rp_turn(rp, i, L=40):
    """The route line's turn at rp[i], from L metres before to L metres after."""
    a, d = i, 0.0
    while a > 0 and d < L: d += dist(rp[a - 1], rp[a]); a -= 1
    b, d = i, 0.0
    while b < len(rp) - 1 and d < L: d += dist(rp[b], rp[b + 1]); b += 1
    if a == i or b == i: return 0
    return turn(bearing(rp[a], rp[i]), bearing(rp[i], rp[b]))

def light_straights(edges, tp, rp, rpi, debug=False, near=0.05, wide=0.06):
    """Traffic lights where the bus goes straight across a road: said like a roundabout's "go straight"
    (635 at New Line Road: the bus waits at the lights on David Road and goes straight on into James Henty
    Drive, and nothing was said, so a driver who doesn't know the route can't tell whether to turn).
    Said "at the lights, go straight onto <road>" where the road changes its name there; where it keeps
    its name, only across a road at least as big as the bus's own ("... to stay on <road>"), so not at
    every set of lights along a main road. A road crossed in two halves (a divided road) is one crossing.
    Returns entries as fork_turns' [(index in rp, "s", text, turn, None, None, None)]."""
    ang = lambda a: (a + 540) % 360 - 180
    real = lambda g: [n for n in (g.get("names") or []) if not REF_RE.fullmatch(n)] or (g.get("names") or [])
    def crossing(k):             # the biggest road crossed at the end of edges[k] (its rank), or None
        e = edges[k]
        if "end_heading" not in e: return None
        rs = [ROAD_RANK[x["road_class"]] for x in ((e.get("end_node") or {}).get("intersecting_edges") or [])
              if x.get("use") == "road" and x.get("road_class") in ROAD_RANK and "begin_heading" in x
              and 50 <= abs(ang(x["begin_heading"] - e["end_heading"])) <= 130]
        return min(rs) if rs else None
    def lit(k):                  # lights at the end of edges[k] or on the way up to it (within `near`)
        run = 0.0
        for j in range(k, -1, -1):
            if j < k: run += edges[j + 1].get("length", 0) or 0
            if run > near: return False
            if edges[j].get("traffic_signal") or (edges[j].get("end_node") or {}).get("traffic_signal"): return True
        return False
    out, k = [], 0
    while k < len(edges) - 1:
        cr = crossing(k)
        if cr is None or edges[k].get("roundabout") or not lit(k): k += 1; continue
        m, run = k, 0.0                           # the far half of a divided road
        for j in range(k + 1, len(edges) - 1):
            run += edges[j].get("length", 0) or 0
            if run > wide: break
            c2 = crossing(j)
            if c2 is not None: m, cr = j, min(cr, c2)
        e, f, k0 = edges[k], edges[m + 1], k
        k = m + 1
        if "begin_heading" not in f or any(g.get("roundabout") for g in edges[k0:m + 2]): continue
        d = ang(f["begin_heading"] - e["end_heading"])
        if abs(d) >= 25: continue
        before = real(e); after = next((real(g) for g in edges[m + 1:m + 8] if real(g)), [])
        own = ROAD_RANK.get(e.get("road_class"), 7)
        # on a motorway or its ramps the only lights are ramp meters on the ramps joining it (642X onto the
        # Gore Hill Freeway: "at the lights, go straight onto Gore Hill Freeway Onramp" said on the motorway)
        if own == 0 or f.get("road_class") == "motorway": continue
        if any(MOTORWAY_RE.search(n) or re.search(r"ramp\b", n, re.I) for n in before[:1] + after[:1]): continue
        if after and before and road_key(after[0]) & road_key(before[0]):
            if cr > own: continue
            text = f"at the lights, go straight to stay on {after[0]}"
        elif after: text = f"at the lights, go straight onto {after[0]}"
        elif cr <= own: text = "at the lights, go straight"
        else: continue
        q = tp[min(e.get("end_shape_index", 0), len(tp) - 1)]
        bi = rpi(min(e.get("end_shape_index", 0), len(tp) - 1))
        # the road pieces can meet straight where the route itself turns at the lights (603 off the North
        # West Transitway onto Merriville Road, Kellyville: a right turn, said "go straight onto Merriville
        # Road"): measured on the route line, a real turn is said as a turn, a bend in between not at all
        rt = rp_turn(rp, bi)
        if abs(rt) >= 35:
            if abs(rt) < 60 or not after or abs(rt) >= 150: continue
            text, dr_ = f"at the lights, turn {'right' if rt > 0 else 'left'} onto {after[0]}", ("r" if rt > 0 else "l")
            LIGHTTURNS.append(f"{rp[bi][0]:.5f},{rp[bi][1]:.5f} {text} ({round(rt)} deg on the route, {round(d)} on the road map)")
            if debug: print("LIGHTTURN " + LIGHTTURNS[-1], flush=True)
            out.append((bi, dr_, text, round(rt), None, None, LIGHTTURNS[-1])); continue
        # the next set of lights just along the same road (a city grid, a road crossed in halves far
        # apart): said once
        if out and out[-1][2] == text and dist(rp[out[-1][0]], rp[bi]) < 250: continue
        why = f"{rp[bi][0]:.5f},{rp[bi][1]:.5f} {text} (from {before[0] if before else '-'}, crossing class {cr}, own {own}, {round(d)} deg)"
        if debug: print("LIGHTS " + why, flush=True)
        out.append((bi, "s", text, round(d), None, None, why))
    return out

REF_RE = re.compile(r"[A-Za-z]{0,2}\d+[A-Za-z]?")
LANE_EXITS = []            # turns added out of a service lane onto the main road of the same name (for the log)

def lane_exit(edges, k, d_o, back=0.5):
    """A turn out of a service lane onto the main road it is named after, which the road map's directions
    leave out because the name stays the same (600 at Castle Hill: the bus interchange is drawn as a lane
    called Old Northern Road; the bus turns left out of it onto Old Northern Road and nothing was said).
    Only where the bus got into the lane from a road of another name (or starts in it), so not where the
    matched path just strays onto a lane beside the road and back. Returns (name, index of the edge where
    the bus entered the lane, or None) or None."""
    e, f = edges[k], edges[k + 1]
    if e.get("use") != "service_road" or f.get("use") not in ("road", "bus", "busway") or not 35 <= abs(d_o) < 150: return None
    real = lambda g: {n.lower() for n in (g.get("names") or []) if not REF_RE.fullmatch(n)}
    have = real(f)
    if not have or not real(e) & have: return None
    run, j = 0.0, k
    while j >= 0 and edges[j].get("use") == "service_road" and real(edges[j]) & have:
        run += edges[j].get("length", 0) or 0
        if run > back: return None
        j -= 1
    if j >= 0 and real(edges[j]) & have: return None           # from the main road itself: a stray, not a lane
    name = next(n for n in f["names"] if n.lower() in have)
    return name, (j + 1 if j >= 0 else None)
BIG_ROADS = {"motorway", "trunk"}    # motorways and highways split into lanes; town streets just change name


def renamed_here(edges, k, f, back=0.15):
    """The bus's road's new name if it took that name within `back` km before the end of edges[k] (route
    numbers left aside), else None."""
    real = lambda g: [n for n in (g.get("names") or []) if not REF_RE.fullmatch(n)]
    new = real(f)
    if not new: return None
    have, run, j = {n.lower() for n in new}, 0.0, k
    while j >= 0 and run <= back:
        old = {n.lower() for n in real(edges[j])}
        if old and not old & have: return new[0]
        run += edges[j].get("length", 0) or 0; j -= 1
    return None

def later_name(edges, k, names, within=0.4, lasting=0.2):
    """The new name of the road from edges[k] on, if it changes (by name, not route number) within
    `within` km and the new name then lasts `lasting` km; else None. Pieces with no name or only a route
    number (junction links) count as part of whichever road they lie on."""
    have = {n.lower() for n in names if not REF_RE.fullmatch(n)}
    if not have: return None
    run, new, run_new = 0.0, None, 0.0
    for f in edges[k:]:
        if f.get("roundabout"): break
        real = {n.lower() for n in (f.get("names") or []) if not REF_RE.fullmatch(n)}
        L = f.get("length", 0) or 0
        if new is None:
            if real and not (real & have):
                new = next(n for n in f["names"] if not REF_RE.fullmatch(n)); newkey = real; run_new = L
            else:
                run += L
                if run > within: return None
        else:
            if real and not (real & newkey): break
            run_new += L
        if new and run_new >= lasting: return new
    return None

DUMP = set()             # route shapes whose raw road-map match is printed (SHOW_BUS), to replay the turn logic offline

def encode(pts, p=1e6):
    out, plat, plon = [], 0, 0
    for la, lo in pts:
        for v, prev in ((round(la * p), plat), (round(lo * p), plon)):
            d = v - prev; d = ~(d << 1) if d < 0 else d << 1
            while d >= 0x20: out.append(chr((0x20 | (d & 0x1f)) + 63)); d >>= 5
            out.append(chr(d + 63))
        plat, plon = round(la * p), round(lo * p)
    return "".join(out)

def guide_route(item):
    """guide_route_1, but a bug in one route shape leaves only that one without road map guidance
    (it used to stop the guidance of every route)"""
    try: return guide_route_1(item)
    except Exception as e:   # noqa: BLE001
        import traceback; traceback.print_exc()
        return item[0], {"v": CACHE_V - 0.5, "ok": False, "man": [], "miss": [], "spurs": 0, "sec": 0,
                         "issues": [{"kind": "no_match", "km": 0, "to_km": 0, "lat": 0, "lon": 0, "detail": f"build error: {str(e)[:100]}"}]}

def guide_route_1(item):
    """Turn list for one route shape: [[s, dir, text], ...] along the timetable line, plus problems."""
    rid, poly = item
    t0 = time.time()
    RENAMED_FORKS.clear(); SIGNALS.clear(); LIGHTTURNS.clear(); FLIPS.clear(); LANE_EXITS.clear(); KEEPDROPS.clear(); STRAIGHTKEEPS.clear()
    pts = decode(poly)
    cum = cum_dist(pts); total = cum[-1]
    cuts = split_route(pts, cum)
    tas = turnarounds(pts)
    first = {}               # the road the route starts on (said when the bus turns onto it from its stand)
    def match_all(cuts):
        man, miss, issues = [], [], []; spurs = 0; forks = 0
        for c in range(len(cuts) - 1):
            a, b = cuts[c], cuts[c + 1]
            piece = pts[a:b + 1]; s0 = cum[a]
            line = Line(piece); want = line.cum[-1]
            try:
                # wider search when the line is off the road (bus lanes, new roads); then, where the timetable
                # has points far apart (country roads), with points filled in between; then letting the bus
                # where the map says it can't go: roads marked no-entry, one-way or no-turn that buses may
                # use (bus-only links, contraflow bus lanes, "except buses" turns, often not in the map).
                # The timetable line says the bus goes there; the length check below keeps it to that line.
                gap = any(dist(piece[i - 1], piece[i]) > 1000 for i in range(1, len(piece)))
                tries = [(30, False, False), (75, False, False)] + ([(30, True, False), (75, True, False)] if gap else []) + \
                        [(30, False, True), (75, False, True)] + ([(75, True, True)] if gap else [])
                for radius, fill, loose in tries:
                    try:
                        rp, raw = match_piece(piece, radius, fill, loose)
                        if rid in DUMP:
                            print("DUMP " + json.dumps({"rid": rid, "c": c, "radius": radius, "rp": encode(rp), "raw": [
                                {k: m.get(k) for k in ("type", "instruction", "b", "e", "roundabout_exit_count", "street_names")}
                                for m in raw]}), flush=True)
                        rc = cum_dist(rp)
                        if abs(rc[-1] - want) > max(300, want * 0.1):
                            raise ValueError(f"poor match ({round(rc[-1])} m vs {round(want)} m)")
                        if loose:              # let through where the map says no: only where it stays on the timetable
                            far, lastc, ps = 0.0, -1e9, 0.0       # line all the way (no wandering off down other roads)
                            for i, p in enumerate(rp):
                                if rc[i] - lastc < 20 and i != len(rp) - 1: continue
                                lastc = rc[i]; d, ps2 = line.locate(p, ps - 200, ps + 800)
                                if d > LOOSE_M: d = min(d, line.locate(p)[0])     # the whole line, to be sure
                                if d < 100: ps = max(ps, ps2)
                                far = max(far, d)
                            if far > LOOSE_M: raise ValueError(f"poor match (up to {round(far)} m from the route line)")
                        break
                    except Exception:          # noqa: BLE001
                        if (radius, fill, loose) == tries[-1]: raise
            except Exception as e:      # noqa: BLE001 - any failure: this stretch keeps route-shape guidance
                msg = str(e).splitlines()[0][:160] if str(e) else type(e).__name__
                miss.append([round(s0), round(cum[b])])
                issues.append({"kind": "no_match", "km": round(s0 / 1000, 1), "to_km": round(cum[b] / 1000, 1),
                               "lat": round(piece[0][0], 5), "lon": round(piece[0][1], 5), "detail": msg})
                continue
            if c == 0 and raw and raw[0].get("type") in (1, 2, 3) and raw[0].get("street_names"):
                first["start"] = raw[0]["street_names"][0]
            # where the road map runs far from the timetable line (sampled about every 20 m)
            run_start = run_max = None; prev_s = 0.0; lastc = -1e9
            for i, p in enumerate(rp):
                if rc[i] - lastc < 20 and i != len(rp) - 1: continue
                lastc = rc[i]
                d, s = line.locate(p, prev_s - 200, prev_s + 800)
                prev_s = max(prev_s, s) if d < DIFF_M * 3 else prev_s
                if d > DIFF_M:
                    if run_start is None: run_start, run_max, run_at = rc[i], d, p
                    if d > run_max: run_max, run_at = d, p
                elif run_start is not None:
                    if rc[i] - run_start >= DIFF_LEN:
                        issues.append({"kind": "differs", "km": round((s0 + s) / 1000, 1), "lat": round(run_at[0], 5),
                                       "lon": round(run_at[1], 5), "detail": f"road map up to {round(run_max)} m from the route line for {round(rc[i] - run_start)} m"})
                    run_start = None
            # turns, placed along the timetable line
            where_s = track(line, rp, rc); pm = []; pmi = []     # pmi: each turn's step in raw
            for mi, m in enumerate(raw):
                if m["type"] not in ROAD_TYPES: continue
                bi = min(m["b"], len(rp) - 1)
                s = where_s[bi]; sg = s0 + s
                if sg < 15 or sg > total - 15: continue
                if m["type"] == 26:
                    net = roundabout_turn(rp, rc, bi, min(m["e"], len(rp) - 1))
                    text, dr = roundabout_text(net, m.get("roundabout_exit_count"), *roundabout_exit_name(raw, mi))
                    pm.append((s, rc[bi], m["type"], [round(sg), dr, text])); pmi.append(mi); continue
                text = (m.get("instruction") or "").rstrip().rstrip(".")
                if not text: continue
                dr = "r" if m["type"] in RIGHT else "l" if m["type"] in LEFT else "u" if m["type"] in (12, 13) else "s"
                # "Bear left/right" where the route hardly bends (the road just changes its name, e.g. onto
                # the T-way at Westmead) is said as "go straight": the bus doesn't turn there. Forks
                # ("keep left/right") are left as they are.
                # (only where the line is drawn closely enough to tell: a line drawn stop to stop in long straight
                # pieces doesn't bend at corners at all - 3576 at Round Corner, Dural, "go straight onto Galston
                # Road" for a plain right turn)
                fine = seg_len(line.cum, s) <= 40
                if m["type"] in (9, 16) and fine and max(abs(line.turn_at(s, 20)), abs(line.turn_at(s, 40))) < 20:
                    text = re.sub(r"^Bear (left|right)", "Go straight", text); dr = "s"
                # "Turn left/right" where the line carries on the same way, only a few metres to the side:
                # where it hardly bends there (the road just changes its name at a crossing) it is said as
                # "go straight"; where it bends a little (3103 onto Morris Grove at William Clarke
                # College) as "bear left/right". Sharp left-then-right steps (offset crossroads, 549 at
                # Swansea) and bigger ones (Nelson Road to Hynds Road) stay turns.
                if m["type"] in (10, 15) and fine:
                    net, side = line.jog(s)
                    bend = max(abs(line.turn_at(s, 20)), abs(line.turn_at(s, 40)))
                    if abs(net) < 25 and side < 12 and bend < 60:
                        if bend < 30: text = re.sub(r"^Turn (left|right)", "Go straight", text); dr = "s"
                        else: text = re.sub(r"^Turn (left|right)", r"Bear \1", text)
                pm.append((s, rc[bi], m["type"], [round(sg), dr, text[0].lower() + text[1:]])); pmi.append(mi)
            # A U-turn where the timetable line runs on (no turn-back of its own) is the matcher slipping
            # into a side street and back out (e.g. 635 at Chapel Close, Cherrybrook). Drop the U-turn and
            # the other turns of that detour: they sit at the same place along the line.
            drop = set()
            for k, (su, ru, ty, _) in enumerate(pm):
                if ty not in (12, 13) or abs(line.turn_at(su)) >= 100: continue
                spurs += 1
                for j, (sj, rj, _, _) in enumerate(pm):
                    if abs(sj - su) <= 25 and abs(rj - ru) <= 250: drop.add(j)
            # The detour starting at a roundabout (635 from John Road: out of the roundabout into Chapel Close,
            # back round it and out onto Franklin Road): the roundabout is said for the road the bus really
            # leaves it onto, the last one of the detour, and the turn measured to that road
            for k, x in enumerate(pm):
                if k in drop or x[2] != 26: continue
                later = [j for j in sorted(drop) if j > k and 0 <= pm[j][0] - x[0] <= 60]
                if not later or not any(pm[j][2] in (12, 13) for j in later): continue
                last = pm[later[-1]]
                mm = re.search(r"\bonto (.+)$", last[3][2])
                if not mm or last[2] in (12, 13): continue
                m0, ml = raw[pmi[k]], raw[pmi[later[-1]]]
                net = roundabout_turn(rp, rc, min(m0["b"], len(rp) - 1), min(ml["e"], len(rp) - 1))
                text, dr = roundabout_text(net, m0.get("roundabout_exit_count"), mm.group(1))
                print(f"SPURRBT {rid} {x[3][0]/1000:.2f} km: {x[3][2]} -> {text}")
                x[3][1], x[3][2] = dr, text; SPURRBT[0] += 1
            kept = [x for j, x in enumerate(pm) if j not in drop]
            fk, rbts = fork_turns(rp, loose, rid in DUMP)
            # roundabout exits counted again from the roads that leave it (see fork_turns)
            for x in kept:
                if x[2] != 26: continue
                mm = re.search(r", (\w+) exit", x[3][2])
                if not mm or mm.group(1) not in ORDINAL: continue
                bi0 = next((m["e"] for m in raw if m["type"] == 26 and rc[min(m["b"], len(rp) - 1)] == x[1]), None)
                if bi0 is None: continue
                near = [(dist(rp[min(bi, len(rp) - 1)], rp[min(bi0, len(rp) - 1)]), n, en) for bi, n, en in rbts]   # where, not how far along (a path going round twice)
                if not near: continue
                dd, n, en = min(near, key=lambda z: z[0])
                if dd > 30 or not 0 < n <= len(ORDINAL): continue
                if ORDINAL[n - 1] != mm.group(1):
                    if rid in DUMP: print(f"RBTFIX {rid} {x[3][0]/1000:.2f} km {mm.group(1)} -> {ORDINAL[n - 1]}: {x[3][2]}")
                    x[3][2] = x[3][2].replace(f", {mm.group(1)} exit", f", {ORDINAL[n - 1]} exit"); RBTFIX[0] += 1
                # a turn that doesn't fit the exit ("turn right, first exit": in Australia the first exit is
                # mostly to the left): the turn measured on the route line was thrown off (the route starting
                # at the roundabout, a curve just before it). Measured again from the roads' own headings;
                # where that doesn't fit either, the exit alone is said.
                # "go all the way around, second exit" where the turn is short of a U-turn (635 back out of
                # Hilliard Drive onto Gough Drive: the bus turns right, second exit): said as the turn it is
                # straight on or a turn, for the first exit (and the third or later), from the roads that meet the
                # roundabout: the route line can bend so gently through it that its turn is measured too small
                # (637 at Dural, Old Northern Road on to the north, 70 degrees left, said "go straight ahead"),
                # and a first exit bending a little is still straight on where no road goes straighter (660 on
                # Gooden Drive, 24 degrees left, no road to the left, said "turn left")
                if (n == 1 or n >= 3) and x[3][1] in "slr":
                    mb = next(m for m in raw if m["type"] == 26 and rc[min(m["b"], len(rp) - 1)] == x[1])
                    ad = rbt_arms(rp, rc, mb["b"], bi0)
                    if ad and ad[0] != x[3][1] and (ad[0] == "s" or rbt_fits(ad[0], n)):
                        nm, same = roundabout_exit_name(raw, raw.index(mb))
                        old = x[3][2]
                        x[3][2], x[3][1] = roundabout_text({"s": 0, "l": -60, "r": 60}[ad[0]], n, nm, same)
                        RBTARMS[0] += 1
                        print(f"RBTARMS {rid} {x[3][0]/1000:.2f} km {old} -> {x[3][2]} (roads {ad[1]}, others {ad[2]}) ({ad[3][0]:.5f},{ad[3][1]:.5f})")
                if x[3][1] == "u" and n == 2 and en is not None and abs(en) < 170:
                    nm, _ = roundabout_exit_name(raw, next(i for i, m in enumerate(raw) if m["type"] == 26 and rc[min(m["b"], len(rp) - 1)] == x[1]))
                    side = "right" if en > 0 else "left"
                    x[3][1], x[3][2] = side[0], f"at the roundabout, turn {side}, second exit" + (f" onto {nm}" if nm else "")
                    if rid in DUMP: print(f"RBTU2 {rid} {x[3][0]/1000:.2f} km -> {x[3][2]} (road headings {en})")
                elif rid in DUMP and x[3][1] == "u": print(f"RBTU {rid} {x[3][0]/1000:.2f} km n={n} road headings {en}: {x[3][2]}")
                if not rbt_fits(x[3][1], n):
                    mi = next(i for i, m in enumerate(raw) if m["type"] == 26 and rc[min(m["b"], len(rp) - 1)] == x[1])
                    nm, same = roundabout_exit_name(raw, mi)
                    t2, d2 = roundabout_text(en, n, nm, same) if en is not None else (None, None)
                    if t2 and rbt_fits(d2, n): x[3][1], x[3][2] = d2, t2
                    else: x[3][1], x[3][2] = "s", f"at the roundabout, take the {ORDINAL[n - 1]} exit" + (f" onto {nm}" if nm else "")
                    if rid in DUMP: print(f"RBTDIR {rid} {x[3][0]/1000:.2f} km -> {x[3][2]} (road headings {en})")
            # forks the directions leave out ("keep left" where the road splits)
            for bi, dr, text, d_o, d_x, ei, lname in fk:
                fs = where_s[bi]; sg = s0 + fs
                if text.startswith("at the lights"):
                    if sg < 15 or sg > total - 15: continue
                    # the road map's own "continue onto ..." there says the same, without the lights
                    same = [x for x in kept if abs(x[0] - fs) < 40 and x[3][1] == "s" and re.match(r"^(continue|go straight)( onto .+)?$", x[3][2])]
                    if same: same[0][3][2], same[0][3][1] = text, dr
                    elif any(abs(x[0] - fs) < 40 for x in kept): continue
                    else: kept.append((fs, rc[bi], 24, [round(sg), dr, text]))
                    SIGNALS.append(lname)
                    if rid in DUMP or dr != "s": print(f"LIGHTSAID {rid} {sg/1000:.2f} km {text}" + (" (for the road map's own)" if same else "") + (f" [{lname}]" if dr != "s" else ""))
                    continue
                if lname:
                    # the turn into the lane was said "onto <the main road>": say it "towards" it, since the
                    # bus only joins that road at the turn out of the lane
                    if ei is not None:
                        for x in kept:
                            mm = re.match(r"^(turn|bear|keep) (left|right) onto (.+)$", x[3][2])
                            if mm and abs(x[0] - where_s[ei]) < 40 and mm.group(3).lower() == lname.lower():
                                x[3][2] = f"{mm.group(1)} {mm.group(2)} towards {mm.group(3)}"
                    if sg < 15 or sg > total - 15 or any(abs(x[0] - fs) < 25 for x in kept): continue
                    kept.append((fs, rc[bi], 24, [round(sg), dr, text])); LANES[0] += 1
                    if rid in DUMP: print(f"LANEEXIT {rid} {sg/1000:.2f} km {text} ({d_o} deg) {rp[bi]}")
                    continue
                if sg < 15 or sg > total - 15 or any(abs(x[0] - fs) < 40 for x in kept): continue
                kept.append((fs, rc[bi], 24, [round(sg), dr, text])); forks += 1
                if rid in DUMP: print(f"FORK {rid} {sg/1000:.2f} km {text} (bus {d_o}, other way {d_x}) {rp[bi]}")
            kept.sort(key=lambda x: x[0])
            man += [x[3] for x in kept]
        man.sort(key=lambda x: x[0])
        return man, miss, issues, spurs

    man, miss, issues, spurs = match_all(cuts)
    # Where the road map has no turn at a turn-around (it can't follow a line that goes up a road and
    # back down it), match again with the route cut there. Turn-arounds at a roundabout are left as
    # they are ("go all the way around").
    need = [(c, L) for c, L in tas if not any(m[1] == "u" and abs(m[0] - c) <= L + 40 for m in man)]
    more = []
    for c, _ in need:
        i = min(range(len(cum)), key=lambda k: abs(cum[k] - c))
        if all(abs(cum[i] - cum[j]) >= 150 for j in cuts + more): more.append(i)
    if more:
        cuts = sorted(cuts + more)
        man, miss, issues, spurs = match_all(cuts)
    # Where a piece still can't be followed, it is mostly one short spot (a bus-only link missing from
    # the map, a road cut in two): match it again in pieces of about 1 km, then 300 m, so only the
    # stretch around that spot is left without the road map, not the whole 8 km piece.
    for step in (1000, 300):
        if not miss: break
        more = []
        for a, b in miss:
            if b - a < 2 * step: continue
            ia, ib = min(bisect.bisect_left(cum, a), len(cum) - 1), min(bisect.bisect_left(cum, b), len(cum) - 1); last = cum[ia]
            for i in range(ia + 1, ib):
                if cum[i] - last >= step and cum[ib] - cum[i] >= step / 2: more.append(i); last = cum[i]
        if not more: break
        cuts = sorted(set(cuts + more))
        man, miss, issues, spurs = match_all(cuts)
        # neighbouring pieces left without the road map: one stretch
        merged = []
        for a, b in miss:
            if merged and a <= merged[-1][1] + 1: merged[-1][1] = b
            else: merged.append([a, b])
        miss = merged
    man = merge_tangles(man, pts)
    # "turn around" at each turn-around, unless the road map already has one there (a roundabout gone
    # all the way around, a U-turn); turns inside the part driven twice (into a turning circle and out)
    # are replaced by it
    # A turn-around round a small loop (635 at the end of Hilliard Drive: in along Broughton Avenue and back
    # out) isn't the same either side of its middle, so the part driven twice is wider than L on one side:
    # turns within 160 m whose spot the bus passes again on the other side of the turn-around (into the
    # loop, out of it) are inside it too ("bear left onto Broughton Avenue, then turn around and come back,
    # then turn left onto Hilliard Drive" said as one "turn around and come back").
    tline = Line(pts)
    def again(s0, c):
        p0 = tline.at(s0); lo, hi = (c, min(total, c + 200)) if s0 < c else (max(0, c - 200), c)
        return any(dist(p0, tline.at(lo + k * 5)) < 25 for k in range(int((hi - lo) / 5) + 1))
    for c, L in tas:
        if c < 60 or c > total - 60: continue
        if any(m[1] == "u" and abs(m[0] - c) <= L + 40 for m in man): continue
        man = [m for m in man if "roundabout" in m[2] or not (c - L - 10 <= m[0] <= c + L + 10 or (abs(m[0] - c) <= 160 and again(m[0], c)))]
        man.append([round(c), "u", "turn around and come back"])
    man.sort(key=lambda x: x[0])
    if rid in DUMP: print(f"PRETIDY {rid} " + json.dumps(man), flush=True)
    man = tidy_final(man, pts, first.get("start"))
    man = motorway_keeps(man)
    man = straight_keeps(man, pts)
    return rid, {"v": CACHE_V, "rf": sorted(set(RENAMED_FORKS)), "fl": sorted(set(FLIPS)), "le": sorted(set(LANE_EXITS)), "sg": sorted(set(SIGNALS)), "kd": sorted(set(KEEPDROPS)), "sk": sorted(set(STRAIGHTKEEPS)), "ok": sum(b - a for a, b in miss) < total - 1, "man": man, "miss": miss, "issues": issues, "spurs": spurs, "start": first.get("start"),
                 "sec": round(time.time() - t0, 2)}


# ---------- diagnosis of the stretches the road map can't follow (build with diag=1) ----------
def match_opts(piece, radius=30, costing="bus", extra=None):
    """match_piece with other costing options; returns the matched length, or raises"""
    shape, last = [], None
    for k, p in enumerate(piece):
        if last is None or k == len(piece) - 1 or dist(last, p) >= 3:
            shape.append({"lat": round(p[0], 6), "lon": round(p[1], 6)}); last = p
    co = {"height": 3.5, "width": 2.55} if costing == "bus" else {}
    co.update(extra or {})
    req = {"shape": shape, "costing": costing, "shape_match": "map_snap", "costing_options": {costing: co},
           "trace_options": {"search_radius": radius}, "directions_options": {"units": "kilometers"}}
    j = ACTOR.trace_route(json.dumps(req)); j = json.loads(j) if isinstance(j, str) else j
    legs = (j.get("trip") or {}).get("legs") or []
    if not legs: raise ValueError("empty answer")
    pts = []
    for leg in legs: pts += decode(leg["shape"], 1e6)
    return cum_dist(pts)[-1], len(legs)

def near_road(p):
    try:
        j = ACTOR.locate(json.dumps({"locations": [{"lat": p[0], "lon": p[1]}], "costing": "bus", "verbose": True}))
        j = json.loads(j) if isinstance(j, str) else j
        out = []
        for e in (j[0].get("edges") or [])[:3]:
            ei, ed = e.get("edge_info") or {}, e.get("edge") or {}
            nm = "/".join(n.get("value", n) if isinstance(n, dict) else str(n) for n in (ei.get("names") or [])[:1]) or "?"
            acc = ed.get("access") or {}
            fw = ed.get("forward"); cls = (ed.get("classification") or {}).get("classification", "")
            out.append(f"{nm}[{cls}{',nobus' if acc and not acc.get('bus', True) else ''}{'' if fw is None else (',fw' if fw else ',bw')}] {round(e.get('distance', 0))}m")
        return "; ".join(out) or "no road near"
    except Exception as ex:   # noqa: BLE001
        return f"locate failed: {str(ex)[:60]}"

def diag_piece(item):
    label, piece = item
    want = cum_dist(piece)[-1]
    def ok(**kw):
        for r in ((30, 75) if "radius" not in kw else (kw.pop("radius"),)):
            try:
                got, legs = match_opts(piece, r, **kw)
                if abs(got - want) <= max(300, want * 0.1): return "ok"
                last = f"{round(got)}m"
            except Exception as ex:   # noqa: BLE001
                last = (str(ex).splitlines() or ["err"])[0][:50]
        return last
    res = {"base": ok(), "r150": ok(radius=150), "oneway": ok(extra={"ignore_oneways": True}),
           "access": ok(extra={"ignore_access": True}), "restr": ok(extra={"ignore_restrictions": True}),
           "closed": ok(extra={"ignore_closures": True}),
           "all": ok(extra={"ignore_oneways": True, "ignore_access": True, "ignore_restrictions": True, "ignore_closures": True}),
           "auto": ok(costing="auto")}
    fixes = [k for k, v in res.items() if k != "base" and v == "ok"]
    # windows of about 400 m: where along the piece the match breaks
    cum = cum_dist(piece); bad = []; i = 0
    while i < len(piece) - 1:
        j = i + 1
        while j < len(piece) - 1 and cum[j] - cum[i] < 400: j += 1
        w = piece[i:j + 1]; wl = cum[j] - cum[i]
        if wl > 30:
            try:
                got, _ = match_opts(w, 30)
                if abs(got - wl) > max(80, wl * 0.25): raise ValueError(f"{round(got)}m vs {round(wl)}m")
            except Exception as ex:   # noqa: BLE001
                try:
                    got, _ = match_opts(w, 75)
                    if abs(got - wl) > max(80, wl * 0.25): raise ValueError(f"{round(got)}m vs {round(wl)}m")
                except Exception as ex2:   # noqa: BLE001
                    mid = w[len(w) // 2]
                    bad.append(f"{mid[0]:.5f},{mid[1]:.5f} ({(str(ex2).splitlines() or ['err'])[0][:40]}; {near_road(mid)})")
        i = j
    return label, round(want), res, fixes, bad

def cmd_diag(data_dir, vdir, cache_path):
    cfg = write_config(vdir)
    with open(cache_path) as f: cache = json.load(f)
    items, seen = [], set()
    for fn in sorted(glob.glob(os.path.join(data_dir, "*", "*", "*.json"))):
        if fn.endswith("index.json"): continue
        with open(fn) as f: d = json.load(f)
        for v in d["directions"]:
            key = v["id"] + "|" + hashlib.sha1(v["poly"].encode()).hexdigest()[:12]
            c = cache.get(key)
            if not c or not c.get("miss") or key in seen: continue
            seen.add(key)
            pts = decode(v["poly"]); cum = cum_dist(pts)
            for a, b in c["miss"]:
                ia = max(0, bisect.bisect_left(cum, a) - 0); ib = min(len(pts) - 1, bisect.bisect_left(cum, b))
                if ib - ia < 1: continue
                items.append((f"{d['city']} {d['bus']} to {v['headsign']} km {a/1000:.1f}-{b/1000:.1f}", pts[ia:ib + 1]))
    print(f"DIAG {len(items)} stretches the road map can't follow")
    tally = collections.Counter(); spots = collections.Counter()
    with mp.Pool(max(1, os.cpu_count() or 1), initializer=init_worker, initargs=(cfg,)) as pool:
        for label, want, res, fixes, bad in pool.imap_unordered(diag_piece, items, chunksize=2):
            tally[",".join(fixes) or "none"] += 1
            for x in bad[:2]: spots[x.split(" ")[0]] += 1
            print(f"DIAG {label} ({want} m) base={res['base']} fixed by: {','.join(fixes) or '-'}" +
                  (f" | fails: {res['all']}" if not fixes else "") + "".join(f"\nDIAGBAD   {b}" for b in bad[:4]), flush=True)
    print("DIAGTALLY " + json.dumps(tally.most_common()))
    # what OpenStreetMap has around the places most routes break at (roads within 60 m and their tags)
    import urllib.request, urllib.parse
    for spot, n in spots.most_common(60):
        la, lo = spot.split(",")
        q = f'[out:json][timeout:25];way(around:60,{la},{lo})[highway];out tags;'
        try:
            ways = None
            for host in ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter",
                         "https://maps.mail.ru/osm/tools/overpass/api/interpreter", "https://overpass-api.de/api/interpreter"):
                try:
                    req = urllib.request.Request(host, data=urllib.parse.urlencode({"data": q}).encode(), headers={"User-Agent": "route-guard-build"})
                    ways = json.load(urllib.request.urlopen(req, timeout=40))["elements"]; break
                except Exception:   # noqa: BLE001
                    time.sleep(5)
            if ways is None: raise ValueError("no overpass server answered")
            keys = ("highway", "name", "access", "motor_vehicle", "vehicle", "bus", "psv", "oneway", "oneway:bus", "maxheight",
                    "maxwidth", "maxweight", "surface", "construction", "area")
            desc = " | ".join(",".join(f"{k}={w['tags'][k]}" for k in keys if k in w["tags"]) for w in ways[:6])
        except Exception as ex:   # noqa: BLE001
            desc = f"overpass failed: {str(ex)[:60]}"
        print(f"DIAGOSM {spot} ({n}) {desc}", flush=True); time.sleep(1)

# ---------- commands ----------
def write_config(vdir):
    from valhalla import get_config
    vdir = os.path.abspath(vdir)
    os.makedirs(os.path.join(vdir, "tiles"), exist_ok=True)
    cfg = get_config(tile_extract="", tile_dir=os.path.join(vdir, "tiles"), verbose=False)
    cfg["mjolnir"]["admin"] = os.path.join(vdir, "admins.sqlite")
    path = os.path.join(vdir, "valhalla.json")
    with open(path, "w") as f: json.dump(cfg, f, indent=1)
    return path

def cmd_tiles(vdir, pbfs):
    cfg = write_config(vdir)
    if subprocess.run(["valhalla_build_admins", "-c", cfg, *pbfs]).returncode:     # only for country rules
        print("::warning::valhalla_build_admins failed; building the road map without it")
    subprocess.run(["valhalla_build_tiles", "-c", cfg, *pbfs], check=True)
    n = sum(len(f) for _, _, f in os.walk(os.path.join(vdir, "tiles")))
    print(f"road map ready: {n} tiles")

def cross_route(keep, polys, where, min_others=2):
    """The same road the same way, the same guidance, whichever bus (603 into Castle Hill said "turn left
    onto Old Northern Road" at a slight bend where 637 and the others on the same road said nothing: 603's
    timetable line is off the road there, so the road map was matched differently). Each turn said on a
    route is checked against the other routes that drive the same stretch the same way there (within 20 m,
    within 20 m of it from 150 m before to 200 m after); where at least two other buses all say the same and this
    route alone says something else (or nothing), it is said as they say. Returns the changes (for the log)."""
    import math as _m
    CELL = 0.001                                           # about 100 m
    cell = lambda q: (int(_m.floor(q[0] / CELL)), int(_m.floor(q[1] / CELL)))
    bus_of = {k: {(city, bus) for _, city, bus, _ in where.get(k, [])} for k in keep}
    L = {}                                                 # key -> (pts, cum)
    for k, c in keep.items():
        if c.get("ok") and polys.get(k):
            pts = decode(polys[k]); L[k] = (pts, cum_dist(pts))
    def at(k, s):
        pts, cum = L[k]; s = max(0.0, min(s, cum[-1]))
        i = bisect.bisect_left(cum, s)
        if i <= 0: return pts[0]
        if i >= len(pts): return pts[-1]
        t = (s - cum[i - 1]) / ((cum[i] - cum[i - 1]) or 1)
        a, b = pts[i - 1], pts[i]
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
    def heads(k, s):
        return bearing(at(k, s - 60), at(k, s - 15)), bearing(at(k, s + 15), at(k, s + 60))
    spots = {}                                             # cells with a turn said in them
    for k in L:
        for m in keep[k]["man"]: spots.setdefault(cell(at(k, m[0])), None)
    segs = collections.defaultdict(list)                   # cell -> [(key, i)] segments of route lines
    for k, (pts, cum) in L.items():
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            c0, c1 = cell(a), cell(b)
            for cx in range(min(c0[0], c1[0]) - 1, max(c0[0], c1[0]) + 2):
                for cy in range(min(c0[1], c1[1]) - 1, max(c0[1], c1[1]) + 2):
                    if (cx, cy) in spots: segs[(cx, cy)].append((k, i))
    def proj(k, i, q):                                     # distance from q to segment i, and where along
        pts, cum = L[k]; a, b = pts[i], pts[i + 1]
        kx = 111320 * _m.cos(_m.radians(q[0]))
        ax, ay, bx, by = (a[1] - q[1]) * kx, (a[0] - q[0]) * 111320, (b[1] - q[1]) * kx, (b[0] - q[0]) * 111320
        dx, dy = bx - ax, by - ay; ll = dx * dx + dy * dy
        t = 0.0 if ll == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / ll))
        return _m.hypot(ax + t * dx, ay + t * dy), cum[i] + t * (cum[i + 1] - cum[i])
    norm = lambda m: (m[1], m[2]) if m else None
    changes, seen = [], set()
    for k in L:
        total = L[k][1][-1]
        for m in list(keep[k]["man"]):
            s = m[0]
            if s < 200 or s > total - 250 or m[2] == "turn around and come back": continue
            q = at(k, s); hin, hout = heads(k, s)
            # the other routes through here the same way: their own turn said here (or none)
            best = {}
            for k2, i in segs.get(cell(q), []):
                if k2 == k or not (bus_of[k2] - bus_of[k]): continue
                d, s2 = proj(k2, i, q)
                if d > 20 or (k2 in best and best[k2][0] <= d): continue
                best[k2] = (d, s2)
            votes = collections.defaultdict(set)           # what is said -> other buses saying it
            members = {}                                   # what is said -> [(route, where along, the turn)]
            for k2, (d, s2) in best.items():
                t2 = L[k2][1][-1]
                if s2 < 150 or s2 > t2 - 150: continue
                h1, h2 = heads(k2, s2)
                if abs(turn(h1, hin)) > 30 or abs(turn(h2, hout)) > 30: continue
                # the same way all along, from 150 m before to 200 m after (not a route turning off at the
                # next corner)
                if s2 < 200 or s2 > t2 - 250 or any(dist(at(k, s + o), at(k2, s2 + o)) > 20 for o in (-150, -100, -50, 50, 100, 150, 200)): continue
                near = [x for x in keep[k2]["man"] if abs(x[0] - s2) <= 40]
                said = min(near, key=lambda x: abs(x[0] - s2)) if near else None
                if said and said[2] == "turn around and come back": continue
                for b in bus_of[k2] - bus_of[k]: votes[norm(said)].add(b)
                members.setdefault(norm(said), []).append((k2, s2, said))
            if not votes: continue
            mine = norm(m)
            others = {v for v, bs in votes.items()}
            if mine in others or len(others) != 1: continue
            (v, bs), = votes.items()
            if len(bs) < min_others: continue
            tag = (k, s)
            if tag in seen: continue
            seen.add(tag)
            names = sorted(f"{b[1]}" for b in bs)[:5]
            mybus = sorted(b[1] for b in bus_of[k])[:2]
            where_ = f"{q[0]:.5f},{q[1]:.5f} {'/'.join(mybus)}"
            # made the same only where it can't be a real difference between the buses: a "go straight" or
            # "stay on" the others don't say, a nameless turn at least three others don't say, or the same
            # turn (same way, same exit) worded differently; anything else is listed to be checked
            if v is None and (mine[0] == "s" and not m[2].startswith("at the roundabout") or NAMELESS_RE.match(m[2]) and len(bs) >= 3):
                keep[k]["man"].remove(m)
                changes.append(f"{where_}: dropped \"{m[2]}\" (nothing said on {', '.join(names)})")
            elif v is not None and v[0] == mine[0] and same_turn(mine[1], v[1], loose=True) and not same_turn(mine[1], v[1]):
                pass                                                   # the same turn, only its road name left out there
            elif v is not None and v[0] == mine[0] and same_turn(mine[1], v[1]):
                m[1], m[2] = v
                changes.append(f"{where_}: \"{mine[1]}\" -> \"{v[1]}\" (as on {', '.join(names)})")
            else:
                # which is right, from the route line and the road map there (see settle); where that leaves
                # no doubt, every bus through here is given it, otherwise listed to be checked
                win, why = settle(k, s, mine, v, at, heads)
                if win is None:
                    DIFFER.append(f"{where_}: \"{mine[1] if mine else ''}\" but \"{v[1] if v else '(nothing)'}\" on {', '.join(names)} ({why})")
                    continue
                group = [(k, s, m)] + [(k2, s2, x) for k2, s2, x in members.get(v, [])]
                for k2, s2, x in group:
                    if win == "mine" and k2 != k:
                        if x is not None: x[1], x[2] = mine
                        elif not any(abs(z[0] - s2) <= 150 and z[1] == mine[0] for z in keep[k2]["man"]):   # said a little off there: not twice
                            keep[k2]["man"].append([round(s2), mine[0], mine[1]]); keep[k2]["man"].sort(key=lambda z: z[0])
                    elif win == "v" and k2 == k:
                        if v is None: keep[k]["man"].remove(m)
                        else: m[1], m[2] = v
                said_ = mine[1] if win == "mine" else (v[1] if v else "(nothing)")
                changes.append(f"{where_}: settled \"{said_}\" over \"{(v[1] if v else '(nothing)') if win == 'mine' else mine[1]}\" on {', '.join(names)} ({why})")
    return changes

def settle(k, s, mine, v, at, heads):
    """Of two things said at the same place on the same road the same way, the one the route line and the
    road map agree with: which way the line turns there (straight within 20 degrees, a turn from 45), at a
    roundabout the exit it leaves by, counted on the roads that meet it, and the name of the road it is on
    just after. Returns ("mine" or "v" or None, why)."""
    cands = {"mine": mine, "v": v}
    hin, hout = heads(k, s)
    t1 = turn(hin, hout)
    t2 = turn(bearing(at(k, s - 40), at(k, s - 10)), bearing(at(k, s + 10), at(k, s + 40)))
    tt = t1 if abs(t1) < abs(t2) else t2                   # the curve near the corner can add to it
    side = lambda t: (re.search(r"\b(left|right|straight|all the way around|U-turn)\b", t) or [None, None])[1]
    why = [f"line turns {round(tt)}"]
    ok = {}
    rb = None
    if any(c and c[1].startswith("at the roundabout") for c in cands.values()):
        rb = rbt_exit(k, s, at)
        if rb: why.append(f"roundabout {rb[0]} exit {rb[1]}")
    for key, c in cands.items():
        if c is None: ok[key] = None if rb else abs(tt) < 20; continue      # nothing said at a roundabout: not settled
        sd = side(c[1])
        if c[1].startswith("keep ") or abs(tt) >= 140: ok[key] = None; continue     # a fork, a U-turn: not by the line
        if c[1].startswith("at the roundabout"):
            if not rb or rb[0] is None: ok[key] = None; continue
            ex = re.search(r"\b(\w+) exit\b", c[1]); ex = ORDINAL.index(ex.group(1)) + 1 if ex and ex.group(1) in ORDINAL else None
            want = {"s": "straight", "l": "left", "r": "right"}.get(rb[0])
            ok[key] = (ex == rb[1]) and (want is None or sd == want or sd is None)
            continue
        if sd in ("left", "right"):
            ok[key] = None if 20 <= abs(tt) < 45 else (abs(tt) >= 45 and (tt > 0) == (sd == "right"))
        elif sd in ("straight", None): ok[key] = None if 20 <= abs(tt) < 45 else abs(tt) < 20
        else: ok[key] = None
    # both fit the way the line goes: the road's name just after, from the road map
    if ok.get("mine") and ok.get("v") and mine and v:
        nm = road_after(at(k, s + 50))
        why.append(f"road after: {'/'.join(nm) or '?'}")
        rd = lambda t: (re.search(r"\b(?:onto|towards|to stay on|on) (.+?)\.?$", t) or [None, None])[1]
        for key, c in cands.items():
            r = rd(c[1]); ok[key] = bool(r and nm and road_key(r) & {x.lower() for x in nm})
    good = [key for key, val in ok.items() if val]
    if len(good) == 1 and all(val is False for key, val in ok.items() if key != good[0]): return good[0], "; ".join(why)
    return None, "; ".join(why)

def rbt_exit(k, s, at):
    """At a roundabout: which way out ("s"/"l"/"r" or None) and the exit number, counting the roads that
    meet it clockwise from the road in. None where the roads can't be told apart."""
    mid = at(k, s + 10)
    try:
        j = ACTOR.locate(json.dumps({"locations": [{"lat": mid[0], "lon": mid[1], "radius": 70}], "costing": "bus", "verbose": True}))
        j = json.loads(j) if isinstance(j, str) else j
    except Exception:                                          # noqa: BLE001
        return None
    E = (j[0].get("edges") or []) if j else []
    ring = [p for x in E if (x.get("edge") or {}).get("round_about") for p in decode(x["edge_info"]["shape"], 1e6)]
    if len(ring) < 3: return None
    c = (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
    R = sum(dist(c, p) for p in ring) / len(ring)
    if R > 60: return None
    arms = []
    for x in E:
        ed = x.get("edge") or {}; cl = ed.get("classification") or {}
        if ed.get("round_about") or cl.get("use") not in ("road", "ramp", "turn_channel", "bus", "busway", "service_road"): continue
        sh = decode(x["edge_info"]["shape"], 1e6)
        if len(sh) < 2: continue
        if dist(c, sh[-1]) < dist(c, sh[0]): sh = sh[::-1]
        if dist(c, sh[0]) > R + 12: continue
        far = next((p for p in sh if dist(sh[0], p) >= 25), sh[-1])
        if dist(c, far) < R + 5: continue
        h = bearing(c, far)
        if all(abs(turn(h, a)) > 30 for a in arms): arms.append(h)
    if len(arms) < 2: return None
    # the route 40 m either side of the roundabout
    pin = next((at(k, s - o) for o in (30, 40, 50, 60) if dist(c, at(k, s - o)) > R + 15), at(k, s - 60))
    pout = next((at(k, s + o) for o in range(30, 130, 10) if dist(c, at(k, s + o)) > R + 15), at(k, s + 120))
    ain = min(arms, key=lambda a: abs(turn(a, bearing(c, pin))))
    aout = min(arms, key=lambda a: abs(turn(a, bearing(c, pout))))
    if ain == aout or abs(turn(ain, bearing(c, pin))) > 30 or abs(turn(aout, bearing(c, pout))) > 30: return None
    order = sorted((a for a in arms if a != ain), key=lambda a: (a - ain) % 360)   # clockwise, driving on the left
    n = order.index(aout) + 1
    net = turn((ain + 180) % 360, aout)
    d = "s" if abs(net) <= 30 else ("r" if net > 0 else "l") if 60 <= abs(net) < 140 else None
    return d, n

def road_after(p):
    """The names of the road at p, from the road map (the nearest road)."""
    try:
        j = ACTOR.locate(json.dumps({"locations": [{"lat": p[0], "lon": p[1], "radius": 15}], "costing": "bus", "verbose": True}))
        j = json.loads(j) if isinstance(j, str) else j
    except Exception:                                          # noqa: BLE001
        return []
    E = (j[0].get("edges") or []) if j else []
    E = [x for x in E if (x.get("edge_info") or {}).get("names")]
    if not E: return []
    x = min(E, key=lambda x: x.get("distance", 99))
    return x["edge_info"]["names"]
DIFFER = []               # the same road the same way, said differently, not made the same (for the log)

def same_turn(a, b, loose=False):
    """The same turn in other words: the same side (or straight), the same roundabout exit."""
    side = lambda t: (re.search(r"\b(left|right|straight|all the way around|U-turn)\b", t) or [None, None])[1]
    exit_ = lambda t: (re.search(r"\b(\w+) exit\b", t) or [None, None])[1]
    kind = lambda t: "rbt" if t.startswith("at the roundabout") else "lights" if t.startswith("at the lights") else "turn" if re.match(r"^(turn|bear|make)", t) else "other"
    road = lambda t: (re.search(r"\b(?:onto|towards|to stay on|on) (.+?)\.?$", t) or [None, None])[1]
    ra, rb = road(a), road(b)
    if ra and rb and not (road_key(ra) & road_key(rb)): return False     # onto another road: to be checked
    if ra and not rb and not loose: return False                            # not to lose the road's name
    return side(a) == side(b) and exit_(a) == exit_(b) and kind(a) == kind(b)

def cmd_guide(data_dir, vdir, cache_path, report_dir):
    cfg = write_config(vdir)
    try:
        with open(cache_path) as f: cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    files = sorted(f for f in glob.glob(os.path.join(data_dir, "*", "*", "*.json")) if not f.endswith("index.json"))
    work, where, polys = {}, {}, {}
    for fn in files:
        with open(fn) as f: d = json.load(f)
        for v in d["directions"]:
            key = v["id"] + "|" + hashlib.sha1(v["poly"].encode()).hexdigest()[:12]
            where.setdefault(key, []).append((fn, d["city"], d["bus"], v["headsign"])); polys[key] = v["poly"]
            c = cache.get(key)
            if not (c and c.get("v") == CACHE_V): work[key] = v["poly"]
    show = {b.strip().upper() for b in os.environ.get("SHOW_BUS", "").split(",") if b.strip()}
    for key, places in where.items():
        if any(bus.upper() in show for _, _, bus, _ in places):
            DUMP.add(key); work[key] = places and next(v["poly"] for fn in [places[0][0]] for v in json.load(open(fn))["directions"]
                                                        if v["id"] + "|" + hashlib.sha1(v["poly"].encode()).hexdigest()[:12] == key)
            print(f"DUMPPOLY {key} {work[key]}")
    print(f"{len(where)} route shapes, {len(where) - len(work)} from cache, {len(work)} to match")
    t0 = time.time(); done = 0
    procs = max(1, os.cpu_count() or 1)
    with mp.Pool(procs, initializer=init_worker, initargs=(cfg,)) as pool:
        for key, res in pool.imap_unordered(guide_route, list(work.items()), chunksize=4):
            cache[key] = res; done += 1
            if done % 250 == 0 or done == len(work):
                print(f"  {done}/{len(work)} matched, {round(time.time() - t0)} s", flush=True)
    keep = {k: cache[k] for k in where if k in cache}       # drop shapes no longer in the timetables
    sp = [c.get("spurs", 0) for c in keep.values()]
    print(f"side-street detours removed: {sum(sp)} in {sum(1 for x in sp if x)} route shapes")
    n_ta = sum(1 for c in keep.values() for m in c["man"] if m[2] == "turn around and come back")
    n_st = sum(1 for c in keep.values() for m in c["man"] if m[2].startswith("go straight"))
    print(f"turn-arounds added: {n_ta}; slight bends said as \"go straight\": {n_st}")
    n_keep = sum(1 for c in keep.values() for m in c["man"] if m[2].startswith("keep "))
    print(f"\"keep left/right\" turns (forks): {n_keep}")
    mw = [(k, m) for k, c in keep.items() for m in c["man"] if re.match(r"^(stay on|continue onto) ", m[2]) and MOTORWAY_RE.search(m[2].split(" ", 2)[-1])]
    print(f"motorway splits said without the side: {len(mw)}")
    for k, m in mw[:40]: print(f"  MWKEEP {where[k][0][1]} {where[k][0][2]} to {where[k][0][3]}: {m[2]}")
    uniq = sorted({x for c in keep.values() for x in c.get("rf", [])})
    print(f"forks onto a newly named big road: {len(uniq)} places")
    for x in uniq[:150]: print(f"  RENAMEDFORK {x}")
    uniq = sorted({x for c in keep.values() for x in c.get("fl", [])})
    print(f"turns said the other way round (route line turns the other way): {len(uniq)} places")
    for x in uniq[:400]:
        print(f"  FLIP {x}")
        # which buses, and the directions either side, to check the turn against the timetable route
        side = re.search(r" -> (left|right) \(", x).group(1)
        orig = re.match(r"^\S+ (.+) -> (?:left|right) \(", x).group(1)
        said = re.sub(r"^turn (left|right)", f"turn {side}", orig)
        for k, c in keep.items():
            if x not in c.get("fl", []): continue
            buses = sorted({f"{city} {bus} to {hs}" for _, city, bus, hs in where.get(k, [])})
            i = next((i for i, m in enumerate(c["man"]) if m[2] == said), None)
            ctx = [f"{m[0]/1000:.2f} km {m[2]}" for m in c["man"][max(0, i - 2):i + 3]] if i is not None else []
            print(f"    FLIPBUS {'; '.join(buses[:6])} | {k} | " + " / ".join(ctx))
    uniq = sorted({x for c in keep.values() for x in c.get("le", [])})
    print(f"turns out of a service lane onto the main road of the same name: {len(uniq)} places")
    for x in uniq[:300]: print(f"  LANEEXIT {x}")
    uniq = sorted({x for c in keep.values() for x in c.get("sg", [])})
    print(f"\"go straight\" at traffic lights: {len(uniq)} places ({sum('onto' in x.split(' (')[0] for x in uniq)} onto a new road name)")
    for x in uniq[:400]:
        bus = next((f"{w[1]} {w[2]}" for k, c in keep.items() if x in c.get("sg", []) for w in where.get(k, [])), "")
        print(f"  LIGHTS {x} | {bus}")
    uniq = sorted({x for c in keep.values() for x in c.get("kd", [])})
    print(f"\"keep left/right to stay on\" left out just before a turn: {len(uniq)} places")
    for x in uniq[:600]:
        bus = next((f"{w[1]} {w[2]}" for k, c in keep.items() if x in c.get("kd", []) for w in where.get(k, [])), "")
        print(f"  KEEPDROP {x} | {bus}")
    uniq = sorted({x for c in keep.values() for x in c.get("sk", [])})
    print(f"\"keep left/right\" said as the road alone where the bus goes straight on: {len(uniq)} places")
    for x in uniq[:800]:
        bus = next((f"{w[1]} {w[2]}" for k, c in keep.items() if x in c.get("sk", []) for w in where.get(k, [])), "")
        print(f"  STRAIGHTKEEP {x} | {bus}")
    tmp = cache_path + ".tmp"
    with open(tmp, "w") as f: json.dump(keep, f, separators=(",", ":"))
    os.replace(tmp, cache_path)
    # the same road the same way, the same guidance on every bus (after the cache is saved: worked out
    # afresh each build from all the routes, so a route matched again doesn't keep an old choice)
    keep = json.loads(json.dumps(keep))
    init_worker(cfg)                                       # the road map, here too (to settle differences)
    xr = cross_route(keep, polys, where)
    print(f"turns made the same as on the other buses along the same road: {len(xr)}")
    for x in xr[:3000]: print(f"  SAMEWAY {x}")
    print(f"the same road the same way said differently, to check: {len(set(DIFFER))}")
    for x in sorted(set(DIFFER))[:3000]: print(f"  SAMEWAYDIFF {x}")

    # write the turns into the route files
    for fn in files:
        with open(fn) as f: d = json.load(f)
        for v in d["directions"]:
            key = v["id"] + "|" + hashlib.sha1(v["poly"].encode()).hexdigest()[:12]
            c = keep.get(key)
            if c and c["ok"]:
                v["guide"] = {"man": c["man"]}
                if c.get("start"): v["guide"]["start"] = c["start"]
                if c["miss"]: v["guide"]["miss"] = c["miss"]
        with open(fn, "w") as f: json.dump(d, f, separators=(",", ":"))

    # SHOW_BUS="642X,600": print those buses' turns in the build log (to check a route without driving it)
    for fn in files:
        with open(fn) as f: d = json.load(f)
        if d["bus"].upper() not in show: continue
        for v in d["directions"]:
            pts = decode(v["poly"]); cum = cum_dist(pts)
            at = lambda s: pts[min(range(len(cum)), key=lambda i: abs(cum[i] - s))]
            print(f"\n== {d['city']} {d['bus']} towards {v['headsign']} ({v.get('desc', '')}, {v.get('km', '?')} km, {v['id']})")
            g = v.get("guide") or {}
            if g.get("start"): print(f"  starts on {g['start']}")
            for s, dr, text in g.get("man", []):
                p = at(s); print(f"  {s/1000:6.2f} km  {dr}  {text}   ({p[0]:.5f},{p[1]:.5f})")
            for a, b in g.get("miss", []): print(f"  km {a/1000:.1f}-{b/1000:.1f}: no road map (route shape guidance)")
            key = v["id"] + "|" + hashlib.sha1(v["poly"].encode()).hexdigest()[:12]
            for i in (keep.get(key) or {}).get("issues", []): print(f"  ! {i['kind']} km {i['km']}: {i['detail']} ({i['lat']},{i['lon']})")

    # report
    os.makedirs(report_dir, exist_ok=True)
    rows, n_ok, n_part, n_none = [], 0, 0, 0
    per_city = collections.defaultdict(lambda: [0, 0, 0])
    for key, places in where.items():
        c = keep.get(key)
        if not c: continue
        k = 2 if not c["ok"] else 1 if c["miss"] else 0
        per_city[places[0][1]][k] += 1
        if not c["ok"]: n_none += 1
        elif c["miss"]: n_part += 1
        else: n_ok += 1
        for fn, city, bus, head in places[:1]:
            for i in c["issues"]:
                rows.append(dict(i, city=city, bus=bus, to=head, id=key.split("|")[0]))
    rows.sort(key=lambda r: (r["city"], len(r["bus"]), r["bus"], r["to"], r["km"]))
    summary = {"shapes": len(where), "full": n_ok, "partly": n_part, "none": n_none,
               "no_match": sum(r["kind"] == "no_match" for r in rows), "differs": sum(r["kind"] == "differs" for r in rows),
               "minutes": round((time.time() - t0) / 60, 1)}
    with open(os.path.join(report_dir, "guide-report.json"), "w") as f:
        json.dump({"summary": summary, "problems": rows}, f, indent=0)
    # one row per place, with every route that has the problem there
    places = {}
    for r in rows:
        k = (r["kind"], round(r["lat"], 3), round(r["lon"], 3))
        g = places.setdefault(k, {"r": r, "routes": []})
        name = f"{r['bus']} to {r['to']}"
        if name not in g["routes"]: g["routes"].append(name)
    order = sorted(places.values(), key=lambda g: (-len(g["routes"]), g["r"]["city"]))
    # per city, in the build log: share of routes with road-map guidance all the way, and where it stops
    for city, (a, b, n) in sorted(per_city.items()):
        print(f"city {city}: {a} whole, {b} part, {n} none ({100 * a / max(1, a + b + n):.0f}% whole)")
        for g in [g for g in order if g["r"]["city"] == city and g["r"]["kind"] == "no_match"][:5]:
            r = g["r"]; print(f"    can't follow: {r['lat']:.5f},{r['lon']:.5f} {r['detail']} - {', '.join(g['routes'][:4])} ({len(g['routes'])})")
    lines = ["## Turn guidance check", "",
             f"- Route shapes: **{summary['shapes']}** — road map for the whole route: **{n_ok}**, "
             f"for part of it: **{n_part}**, not at all: **{n_none}**",
             f"- Places where the road map can't follow a route: **{sum(k[0] == 'no_match' for k in places)}**",
             f"- Places where the road map is far from the route line: **{sum(k[0] == 'differs' for k in places)}**", "",
             "Most routes affected first.", "",
             "| City | Problem | Routes | Map |", "|---|---|---|---|"]
    for g in order[:300]:
        r = g["r"]
        what = ("Road map can't follow the route from here (%s)" % r["detail"]) if r["kind"] == "no_match" else r["detail"]
        names = ", ".join(g["routes"][:6]) + (f" (+{len(g['routes']) - 6} more)" if len(g["routes"]) > 6 else "")
        lines.append(f"| {r['city']} | {what} | {len(g['routes'])}: {names} | "
                     f"[map](https://www.openstreetmap.org/?mlat={r['lat']}&mlon={r['lon']}#map=18/{r['lat']}/{r['lon']}) |")
    if len(order) > 300: lines.append(f"\n…and {len(order) - 300} more places in guide-report.json")
    with open(os.path.join(report_dir, "guide-report.md"), "w") as f: f.write("\n".join(lines) + "\n")
    print(json.dumps(summary))

def cmd_areas(data_dir, out_path):
    """osmium extract config: one box per city around all of its routes (plus about 5 km), so the road
    map covers every route, also the ones running out of town (Coolgardie, Cape Jervis, Mundaring)."""
    boxes = {}
    for fn in glob.glob(os.path.join(data_dir, "*", "*", "*.json")):
        if fn.endswith("index.json"): continue
        with open(fn) as f: d = json.load(f)
        b = boxes.setdefault(d["city"], [180, 90, -180, -90])
        for v in d["directions"]:
            for la, lo in decode(v["poly"]):
                b[0] = min(b[0], lo); b[1] = min(b[1], la); b[2] = max(b[2], lo); b[3] = max(b[3], la)
    # about 5 km around, rounded out to 0.1 degree so small route changes keep the same boxes (and the
    # same road map: its cache key is made from these boxes)
    M = 0.05
    bx = [[math.floor((b[0] - M) * 10) / 10, math.floor((b[1] - M) * 10) / 10,
           math.ceil((b[2] + M) * 10) / 10, math.ceil((b[3] + M) * 10) / 10] for b in boxes.values()]
    merged = True                                   # boxes that overlap become one (fewer, faster extracts)
    while merged:
        merged = False
        for i in range(len(bx)):
            for j in range(i + 1, len(bx)):
                a, b = bx[i], bx[j]
                if a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]:
                    bx[i] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]; del bx[j]
                    merged = True; break
            if merged: break
    bx.sort()
    ext = [{"output": f"part-{k}.osm.pbf", "bbox": [round(x, 1) for x in b]} for k, b in enumerate(bx)]
    # osmium's memory grows with the number of extracts done at once (8 at once ran the build machine
    # out of memory): one per pass
    for n, e in enumerate(ext):
        with open(f"{out_path[:-5]}-{n}.json", "w") as f: json.dump({"directory": ".", "extracts": [e]}, f, indent=1)
    for e in ext: print(e["output"], e["bbox"])

if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "areas": cmd_areas(sys.argv[2], sys.argv[3]); sys.exit()
    if len(sys.argv) >= 4 and sys.argv[1] == "tiles": cmd_tiles(sys.argv[2], sys.argv[3:])
    elif len(sys.argv) == 6 and sys.argv[1] == "guide": cmd_guide(*sys.argv[2:])
    elif len(sys.argv) == 5 and sys.argv[1] == "diag": cmd_diag(*sys.argv[2:])
    else: sys.exit(__doc__)
