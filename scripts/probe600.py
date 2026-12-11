import json, glob, math, sys
def dec(s, f):
    pts=[]; i=la=lo=0
    while i < len(s):
        for k in (0,1):
            sh=r=0
            while True:
                b=ord(s[i])-63; i+=1; r|=(b&0x1f)<<sh; sh+=5
                if b<0x20: break
            d=~(r>>1) if r&1 else r>>1
            if k==0: la+=d
            else: lo+=d
        pts.append((la/f, lo/f))
    return pts
def dm(a,b):
    k=111320*math.cos(math.radians(a[0])); return math.hypot((a[0]-b[0])*111320,(a[1]-b[1])*k)
def segd(p,a,b):
    k=111320*math.cos(math.radians(p[0]))
    ax,ay=(a[1]-p[1])*k,(a[0]-p[0])*111320; bx,by=(b[1]-p[1])*k,(b[0]-p[0])*111320
    dx,dy=bx-ax,by-ay; L=dx*dx+dy*dy; t=0 if L==0 else max(0,min(1,-(ax*dx+ay*dy)/L))
    return math.hypot(ax+t*dx, ay+t*dy)
fixes={'15:10:04':(-33.73959,151.06684),'15:11:57':(-33.73956,151.06614),'15:12:00':(-33.73951,151.06595),'15:12:16':(-33.73933,151.06568),'15:12:28':(-33.73743,151.06347),'15:12:51':(-33.73645,151.06159)}
C=(-33.7395,151.0662)
for bus in sys.argv[1:]:
  for f in glob.glob(f'site/data/*/sydney/{bus}.json'):
    j=json.load(open(f)); print('FILE',f)
    for d in j['directions']:
        for prec in (1e5,1e6):
            P=dec(d['poly'],prec)
            if abs(P[0][0])<90 and abs(P[0][0]+33.7)<2: break
        near=[(i,p) for i,p in enumerate(P) if dm(p,C)<250]
        if not near: continue
        print(' DIR',d.get('id'),d.get('headsign'),d.get('desc'),'prec',prec,'npts',len(P))
        for i,p in near: print('   pt',i,'%.6f,%.6f'%p, 'd2C %.0f'%dm(p,C))
        for t,q in fixes.items():
            print('   fix',t,'dist to line %.1f m'%min(segd(q,P[i],P[i+1]) for i in range(len(P)-1)))
