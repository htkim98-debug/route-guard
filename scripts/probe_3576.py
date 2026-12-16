import json, math, sys
sys.path.insert(0, 'scripts')
from build_guide import decode
d = json.load(open('site/data/nsw/sydney/3576.json'))
c = (-33.6812, 151.0285)
for v in d['directions']:
    keys = {k: v[k] for k in v if k not in ('poly', 'guide', 'stops')}
    print('VARIANT', json.dumps(keys)[:300])
    pts = decode(v['poly']) if isinstance(v.get('poly'), str) else v.get('pts') or []
    for i, p in enumerate(pts):
        dy = (p[0]-c[0])*111320; dx = (p[1]-c[1])*111320*math.cos(math.radians(c[0]))
        if math.hypot(dx, dy) < 250: print(' PT', i, round(p[0], 6), round(p[1], 6), round(dx), round(dy))
    g = v.get('guide')
    if g:
        for m in (g.get('man') or [])[:12]: print(' MAN', m)
