"""pass 2: draft YOLO labels from pass-1 output (person tracks + PPE detections), CSS class ids.
Writes data/site_footage_2026-12-06/draft/<file>.json with per-person states + final boxes (to review)."""
import os as _os
ROOT=_os.path.abspath(_os.path.join(_os.path.dirname(__file__),'..','..'))
import json, glob, os, collections
D=ROOT+'/data/site_footage_2026-12-06'
NAMES=['Hardhat','Mask','NO-Hardhat','NO-Mask','NO-Safety Vest','Person','Safety Cone','Safety Vest','machinery','vehicle']
HEAD={'Hardhat':1,'NO-Hardhat':0}; VEST={'Safety Vest':1,'NO-Safety Vest':0}
def inside(c,b,y0,y1):
    x1,y_1,x2,y2=b; h=y2-y_1
    return x1-0.05*(x2-x1)<=c[0]<=x2+0.05*(x2-x1) and y_1+y0*h<=c[1]<=y_1+y1*h
def ctr(b): return ((b[0]+b[2])/2,(b[1]+b[3])/2)
def iou(a,b):
    ix=max(0,min(a[2],b[2])-max(a[0],b[0])); iy=max(0,min(a[3],b[3])-max(a[1],b[1])); i=ix*iy
    return i/((a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-i+1e-9)
def rel(b,p):  # box relative to person box
    w,h=p[2]-p[0],p[3]-p[1]; return [(b[0]-p[0])/w,(b[1]-p[1])/h,(b[2]-p[0])/w,(b[3]-p[1])/h]
def absb(r,p):
    w,h=p[2]-p[0],p[3]-p[1]; return [p[0]+r[0]*w,p[1]+r[1]*h,p[0]+r[2]*w,p[1]+r[3]*h]
def kp_head(k,p):
    pts=[k[i] for i in range(5) if k[i][2]>0.4]
    if len(pts)<2: return None
    xs=[q[0] for q in pts]; ys=[q[1] for q in pts]; s=max(max(xs)-min(xs),0.09*(p[3]-p[1]))*1.5
    cx,cy=sum(xs)/len(xs),min(ys); return [cx-s/2,cy-s*0.9,cx+s/2,cy+s*0.25]
def kp_torso(k):
    pts=[k[i] for i in (5,6,11,12) if k[i][2]>0.4]
    if len(pts)<3: return None
    xs=[q[0] for q in pts]; ys=[q[1] for q in pts]; pad=0.15*(max(xs)-min(xs))
    return [min(xs)-pad,min(ys)-0.05*(max(ys)-min(ys)),max(xs)+pad,max(ys)]
os.makedirs(D+'/draft',exist_ok=True)
for jf in sorted(glob.glob(D+'/raw/*.json')):
    recs=json.load(open(jf)); clip=os.path.basename(jf)[:-5]
    # per frame, per person: match head + vest items
    for r in recs:
        used=set()
        people=sorted(r['people'],key=lambda p:-(p['box'][3]-p['box'][1]))
        for p in people:
            p['head']=p['vest']=None
            if p['box'][3]-p['box'][1]<60: p['small']=True
            for kind,cls,y0,y1 in (('head',HEAD,-0.08,0.3),('vest',VEST,0.1,0.75)):
                best=None
                for j,(n,s,*b) in enumerate(r['ppe']):
                    if n in cls and j not in used and s>=0.2 and inside(ctr(b),p['box'],y0,y1) and (best is None or s>best[1]):
                        best=(n,s,b,j)
                if best: used.add(best[3]); p[kind]={'state':cls[best[0]],'conf':best[1],'box':best[2]}
    # per track vote
    if clip!='photos':
        votes=collections.defaultdict(lambda:{'head':collections.Counter(),'vest':collections.Counter()})
        for r in recs:
            for p in r['people']:
                for kind in ('head','vest'):
                    if p[kind] and p[kind]['conf']>=0.35: votes[p['id']][kind][p[kind]['state']]+=p[kind]['conf']
    out=[]
    for i,r in enumerate(recs):
        boxes=[]; people=[]
        for p in r['people']:
            st={}
            for kind in ('head','vest'):
                v=votes[p['id']][kind] if clip!='photos' else collections.Counter()
                frame=p[kind]
                if frame and (frame['conf']>=0.5 or not v): s,src=frame['state'],'frame'
                elif v: s,src=v.most_common(1)[0][0],'track'
                elif frame: s,src=frame['state'],'frame-low'
                else: s,src=None,'none'
                # box: own frame box, else nearest frame of the same track, else keypoints
                b=frame['box'] if frame else None
                if b is None and clip!='photos':
                    for d in sorted(range(len(recs)),key=lambda j:abs(j-i))[1:6]:
                        q=next((x for x in recs[d]['people'] if x['id']==p['id'] and x[kind]),None)
                        if q: b=absb(rel(q[kind]['box'],q['box']),p['box']); src+='+near'; break
                if b is None and s is not None:
                    b=(kp_head if kind=='head' else lambda k,pb: kp_torso(k))(p['kpts'],p['box']); src+='+kp' if b else '+nobox'
                st[kind]={'state':s,'src':src,'box':b,'frame_state':frame['state'] if frame else None,'frame_conf':round(frame['conf'],2) if frame else None}
            people.append({'id':p['id'],'box':p['box'],'small':p.get('small',False),**st})
        others=[[n,s,b] for n,s,*b in r['ppe'] if n in ('Mask','NO-Mask','Safety Cone','machinery','vehicle') and s>=0.4]
        out.append({'file':r['file'],'w':r['w'],'h':r['h'],'people':people,'others':others})
    json.dump(out,open(D+f'/draft/{clip}.json','w'))
    srcs=collections.Counter(pp[k]['src'] for o in out for pp in o['people'] for k in ('head','vest'))
    print(clip,len(out),'frames',sum(len(o['people']) for o in out),'people',dict(srcs))
