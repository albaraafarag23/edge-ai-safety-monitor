# pass 1: per clip, track people (pose model) on every frame; at 2 fps save the frame + PPE detections
import os as _os
ROOT=_os.path.abspath(_os.path.join(_os.path.dirname(__file__),'..','..'))
import cv2, json, glob, os, sys
from ultralytics import YOLO
R=ROOT+''; D=R+'/data/site_footage_2026-12-06'
os.makedirs(D+'/frames',exist_ok=True); os.makedirs(D+'/raw',exist_ok=True)
ppe=YOLO(R+'/models/construction_ppe.pt')
def ppe_dets(img):
    r=ppe.predict(img,imgsz=1280,conf=0.15,verbose=False)[0]
    return [[r.names[int(c)],float(s),*map(float,b)] for c,s,b in zip(r.boxes.cls,r.boxes.conf,r.boxes.xyxy)]
def ppl(r):
    out=[]
    if r.boxes is None: return out
    ids=r.boxes.id.int().tolist() if r.boxes.id is not None else [-1]*len(r.boxes)
    for i,(b,s) in enumerate(zip(r.boxes.xyxy.tolist(),r.boxes.conf.tolist())):
        out.append({'id':ids[i],'conf':s,'box':b,'kpts':r.keypoints.data[i].tolist()})
    return out
for v in sorted(glob.glob(D+'/proxy/*.mp4')):
    name=os.path.basename(v)[:-4]; outj=D+f'/raw/{name}.json'
    if os.path.exists(outj): continue
    pose=YOLO(R+'/models/yolo11m-pose.pt')
    cap=cv2.VideoCapture(v); fps=cap.get(5); step=15; recs=[]; k=0
    os.makedirs(D+f'/frames/{name}',exist_ok=True)
    while True:
        ok,f=cap.read()
        if not ok: break
        if k%3: k+=1; continue
        r=pose.track(f,imgsz=1280,conf=0.3,persist=True,tracker='bytetrack.yaml',verbose=False)[0]
        if k%step==0:
            fn=f'{name}_{k:05d}.jpg'; cv2.imwrite(D+f'/frames/{name}/{fn}',f,[cv2.IMWRITE_JPEG_QUALITY,93])
            recs.append({'file':fn,'frame':k,'t':k/fps,'w':f.shape[1],'h':f.shape[0],'people':ppl(r),'ppe':ppe_dets(f)})
        k+=1
    json.dump(recs,open(outj,'w')); print(name,len(recs),flush=True)
# photos: resize long side 1920
pose=YOLO(R+'/models/yolo11m-pose.pt'); recs=[]; os.makedirs(D+'/frames/photos',exist_ok=True)
for p in sorted(glob.glob(D+'/photos/*.jpg')):
    im=cv2.imread(p); s=1920/max(im.shape[:2]); im=cv2.resize(im,None,fx=s,fy=s,interpolation=cv2.INTER_AREA)
    fn=os.path.basename(p); cv2.imwrite(D+'/frames/photos/'+fn,im,[cv2.IMWRITE_JPEG_QUALITY,93])
    r=pose.predict(im,imgsz=1280,conf=0.3,verbose=False)[0]
    recs.append({'file':fn,'frame':0,'t':0,'w':im.shape[1],'h':im.shape[0],'people':ppl(r),'ppe':ppe_dets(im)})
json.dump(recs,open(D+'/raw/photos.json','w')); print('photos',len(recs))
