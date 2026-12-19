import json, gzip, base64
raw = open('site/data/nsw/sydney/622.json', 'rb').read()
d = json.loads(raw)
for v in d['directions']: print('VARIANT', json.dumps({k: v[k] for k in v if k not in ('poly','guide','stops')})[:300])
b = base64.b64encode(gzip.compress(raw)).decode()
for i in range(0, len(b), 4000): print('B64', b[i:i+4000])
