import os as _os
ROOT=_os.path.abspath(_os.path.join(_os.path.dirname(__file__),'..','..'))
import json,glob,os,cv2,numpy as np,sys
D=ROOT+'/data/site_footage_2026-12-06'; OUT=os.environ.get('REVIEW_DIR','outputs/dataset_checks/site_2026-12-06')
os.makedirs(OUT,exist_ok=True)
TEST={'IMG_1071','IMG_1079','IMG_1080','IMG_1094','IMG_1095','IMG_1100','IMG_1101','IMG_1103','IMG_1104','IMG_1105'}
TEST_PHOTOS={'IMG_1090.jpg','IMG_1091.jpg','IMG_1092.jpg','IMG_4793.jpg','IMG_4794.jpg'}
split={}; items=[]
for jf in sorted(glob.glob(D+'/draft/*.json')):
    clip=os.path.basename(jf)[:-5]; recs=json.load(open(jf))
    for i,r in enumerate(recs):
        test = clip in TEST or r['file'] in TEST_PHOTOS
        if test and clip!='photos' and i%2: continue      # test: 1 frame per second
        split[r['file']]='test' if test else 'train'
        for pi,p in enumerate(r['people']):
            unsure=any(p[k]['src']!='frame' or (p[k]['frame_conf'] or 0)<0.6 for k in ('head','vest'))
            if test or unsure or clip=='photos': items.append((('test' if test else 'train'),clip,r['file'],pi,p))
json.dump(split,open(D+'/split.json','w'),indent=0)
COL={('head',1):(0,200,0),('head',0):(0,0,255),('vest',1):(0,220,255),('vest',0):(255,0,255)}
idx=[]
for part in ('test','train'):
    its=[x for x in items if x[0]==part]; tiles=[]
    for n,(s,clip,fn,pi,p) in enumerate(its):
        im=cv2.imread(f"{D}/frames/{clip}/{fn}"); x1,y1,x2,y2=p['box']; w,h=x2-x1,y2-y1
        X1,Y1,X2,Y2=int(max(0,x1-.15*w)),int(max(0,y1-.1*h)),int(min(im.shape[1],x2+.15*w)),int(min(im.shape[0],y2+.05*h))
        for k in ('head','vest'):
            if p[k]['box'] and p[k]['state'] is not None:
                b=list(map(int,p[k]['box'])); cv2.rectangle(im,b[:2],b[2:],COL[(k,p[k]['state'])],max(2,int(h/150)))
        c=im[Y1:Y2,X1:X2]; s=260/max(c.shape[:2]); c=cv2.resize(c,(max(1,int(c.shape[1]*s)),max(1,int(c.shape[0]*s))))
        t=np.full((300,270,3),255,np.uint8); t[:c.shape[0],:c.shape[1]]=c
        hs={1:'HAT',0:'noHAT',None:'?'}[p['head']['state']]; vs={1:'VEST',0:'noVEST',None:'?'}[p['vest']['state']]
        cv2.putText(t,f"{n} {hs} {vs}",(3,292),0,0.55,(0,0,0),2)
        tiles.append(t); idx.append({'part':part,'n':n,'clip':clip,'file':fn,'pi':pi})
    for sh in range(0,len(tiles),35):
        T=tiles[sh:sh+35]; T+= [np.full((300,270,3),255,np.uint8)]*(35-len(T))
        cv2.imwrite(f"{OUT}/{part}_{sh//35:02d}.jpg",np.vstack([np.hstack(T[i:i+7]) for i in range(0,35,7)]),[cv2.IMWRITE_JPEG_QUALITY,80])
    print(part,len(its),'crops',(len(its)+34)//35,'sheets')
json.dump(idx,open(OUT+'/index.json','w'))
