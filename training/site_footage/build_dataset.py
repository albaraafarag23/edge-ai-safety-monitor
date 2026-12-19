import os as _os
ROOT=_os.path.abspath(_os.path.join(_os.path.dirname(__file__),'..','..'))
import json,os,shutil,collections,sys

D=ROOT+'/data/site_footage_2026-12-06'; RV=os.environ.get('REVIEW_DIR','outputs/dataset_checks/site_2026-12-06')
NAMES=['Hardhat','Mask','NO-Hardhat','NO-Mask','NO-Safety Vest','Person','Safety Cone','Safety Vest','machinery','vehicle']; CID={n:i for i,n in enumerate(NAMES)}
idx=json.load(open(RV+'/index.json')); split=json.load(open(D+'/split.json'))
raw={}; import glob
for jf in glob.glob(D+'/raw/*.json'): raw[os.path.basename(jf)[:-5]]={r['file']:r for r in json.load(open(jf))}
draft={os.path.basename(j)[:-5]:{r['file']:r for r in json.load(open(j))} for j in glob.glob(D+'/draft/*.json')}
def iou(a,b):
    ix=max(0,min(a[2],b[2])-max(a[0],b[0])); iy=max(0,min(a[3],b[3])-max(a[1],b[1])); i=ix*iy
    return i/((a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-i+1e-9)
def kp_head(k,p):
    pts=[k[i] for i in range(5) if k[i][2]>0.4]
    h=p[3]-p[1]; w=p[2]-p[0]
    if len(pts)>=2:
        xs=[q[0] for q in pts]; ys=[q[1] for q in pts]; s=max(max(xs)-min(xs),0.09*h)*1.5; cx,cy=sum(xs)/len(xs),min(ys)
        return [cx-s/2,cy-s*0.9,cx+s/2,cy+s*0.25]
    s=min(w*0.5,0.14*h); cx=(p[0]+p[2])/2; return [cx-s/2,p[1],cx+s/2,p[1]+s]
def kp_vest(k,p):
    pts=[k[i] for i in (5,6,11,12) if k[i][2]>0.4]
    if len(pts)>=3:
        xs=[q[0] for q in pts]; ys=[q[1] for q in pts]; pad=0.15*(max(xs)-min(xs)); return [min(xs)-pad,min(ys)-0.05*(max(ys)-min(ys)),max(xs)+pad,max(ys)]
    h=p[3]-p[1]; return [p[0],p[1]+0.18*h,p[2],p[1]+0.6*h]
corr={'test':json.load(open(RV+'/corrections_test.json')),'train':json.load(open(RV+'/corrections_train.json'))}
edits=collections.defaultdict(dict); dropf=set()
for part in ('test','train'):
    c=corr[part]; L=[i for i in idx if i['part']==part]
    for n in c.get('rm',[]): edits[(L[n]['file'],L[n]['pi'])]['rm']=True
    for k,v in {**c.get('set',{}),**c.get('set_extra',{})}.items():
        e=edits[(L[int(k)]['file'],L[int(k)]['pi'])]
        for kind,val in zip(('head','vest'),v):
            if val is not None: e[kind]=None if val=='x' else val
    for n in c.get('kp_head',[]): edits[(L[n]['file'],L[n]['pi'])]['kp_head']=True
    for n in c.get('kp_vest',[]): edits[(L[n]['file'],L[n]['pi'])]['kp_vest']=True
    for n in c.get('drop_frames_of',[]): dropf.add(L[n]['file'])
dropc=set(corr['test']['drop_clips'])|set(corr['train']['drop_clips'])
VAL={'IMG_1073'}
Y=D+'/yolo'; shutil.rmtree(Y,ignore_errors=True)
stats=collections.Counter(); per=collections.defaultdict(collections.Counter)
for clip,frames in sorted(draft.items()):
    if clip in dropc: continue
    for fn,r in frames.items():
        if fn not in split or fn in dropf: continue
        part=split[fn]; part='val' if (part=='train' and clip in VAL) else part
        rawp={i:p for i,p in enumerate(raw[clip][fn]['people'])}
        W,H=r['w'],r['h']; lines=[]
        def add(name,b):
            x1,y1,x2,y2=max(0,b[0]),max(0,b[1]),min(W,b[2]),min(H,b[3])
            if x2-x1<2 or y2-y1<2: return
            lines.append(f"{CID[name]} {(x1+x2)/2/W:.6f} {(y1+y2)/2/H:.6f} {(x2-x1)/W:.6f} {(y2-y1)/H:.6f}"); per[part][name]+=1
        for pi,p in enumerate(r['people']):
            e=edits.get((fn,pi),{})
            if e.get('rm'): stats['removed']+=1; continue
            add('Person',p['box']); k=rawp[pi]['kpts']
            for kind,(yes,no),kpf in (('head',('Hardhat','NO-Hardhat'),kp_head),('vest',('Safety Vest','NO-Safety Vest'),kp_vest)):
                st=e[kind] if kind in e else p[kind]['state']
                if st is None: continue
                b=p[kind]['box']
                if b is None or e.get('kp_'+kind) or (kind in e and p[kind]['state'] is None): b=kpf(k,p['box'])
                add(yes if st==1 else no,b)
        kept=[]
        for n,s,b in sorted(r['others'],key=lambda o:-o[1]):
            if all(n!=m or iou(b,bb)<0.5 for m,_,bb in kept): kept.append((n,s,b))
        for n,s,b in kept: add(n,b)
        os.makedirs(f"{Y}/images/{part}",exist_ok=True); os.makedirs(f"{Y}/labels/{part}",exist_ok=True)
        os.symlink(f"{D}/frames/{clip}/{fn}",f"{Y}/images/{part}/{fn}")
        open(f"{Y}/labels/{part}/{fn[:-4]}.txt",'w').write('\n'.join(lines)+'\n'); stats[part]+=1
open(Y+'/data.yaml','w').write(f"path: {Y}\ntrain: images/train\nval: images/val\ntest: images/test\nnc: 10\nnames: {NAMES}\n")
print(dict(stats))
for part in per: print(part,dict(per[part]))
