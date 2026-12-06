"""Offline replay of the live detector + rule engine on a video file (mirrors cv_pipeline/main.py run_live_mode).
usage: replay.py <video> <out.json> [--model models/construction_ppe.pt] [--no-zones]"""
import os as _os
ROOT=_os.path.abspath(_os.path.join(_os.path.dirname(__file__),'..','..'))
import sys, os, json, argparse, time
from datetime import datetime, timedelta, timezone
R=ROOT+''
sys.path[:0]=[R+'/cv_pipeline', R+'/event_engine']
os.environ.setdefault('TEST_MODE','false')
import cv2
from ultralytics import YOLO
import main as cvm
from falls import FallWatch
from plugin_config import load_plugin, model_specs, build_config, model_paths
from rules import RuleEngine
ap=argparse.ArgumentParser(); ap.add_argument('video'); ap.add_argument('out'); ap.add_argument('--model',default=None)
ap.add_argument('--plugin',default='construction_safety'); a=ap.parse_args()
plugin=load_plugin(R+'/plugins',a.plugin)
paths=model_paths(plugin,R+'/models',a.model,False)
loaded={p:YOLO(p,task="classify" if s.get("crop_from") else "pose" if s.get("pose") else "detect") for p,s in zip(paths,model_specs(plugin)) if os.path.exists(p)}
cfg=build_config(plugin,[loaded[p].names if p in loaded else None for p in paths],R+'/models',a.model,False)
ver={m.model_path:YOLO(m.fall.verifier_path,task='classify') for m in cfg.models if m.fall}
rules=[r for r in plugin['rules'] if r['type']!='zone']   # zone polygons are placeholders until the camera is mounted
engine=RuleEngine({plugin['plugin_id']:{**plugin,'rules':rules}},site_tz='Africa/Cairo')
class U: pass
unit=U(); unit.stillness={}; unit.falls={}; unit.last={}; unit.frame_id=0
cap=cv2.VideoCapture(a.video); fps=cap.get(5) or 30; T0=datetime(2026,12,6,10,0,tzinfo=timezone.utc)
frames=[]; incidents=[]; n=0
while True:
    ok,full=cap.read()
    if not ok: break
    img=cv2.resize(full,(full.shape[1]//2,full.shape[0]//2),interpolation=cv2.INTER_AREA); scale=2.0
    now=n/fps; unit.frame_id+=1; dets=[]
    for m in cfg.models:
        if (unit.frame_id-1)%m.every_n_frames==0:
            model=loaded[m.model_path]
            if m.crop_from: unit.last[m.model_path]=cvm.classify_people(model,m,img,dets,scale)
            else:
                r=model.predict(img,conf=m.min_confidence,classes=m.class_ids,imgsz=m.imgsz,verbose=False)[0]
                if m.fall: found=cvm.fall_check(unit,m,ver.get(m.model_path),img,r,scale,now)
                else: found=cvm.postures(r,m,scale) if m.pose else cvm.detect(model,m,r.boxes,scale,img.shape[1])
                unit.last[m.model_path]=cvm.add_stillness(unit,m.model_path,found) if (m.pose or m.still or m.fall) else found
        dets+=unit.last.get(m.model_path,[])
    for m in cfg.models:
        if m.fall: unit.falls.setdefault(m.model_path,FallWatch()).note_people(now,[d['bbox'] for d in dets if d['class_name']==m.fall.upright_class])
    internal={c for m in cfg.models for c in m.internal}
    dets=[d for d in dets if d['class_name'] not in internal]
    ev={'timestamp':(T0+timedelta(seconds=now)).isoformat(),'camera_id':'cam_01','frame_id':n,'plugin_id':plugin['plugin_id'],
        'frame_size':[full.shape[1],full.shape[0]],'detections':dets}
    for inc in engine.process(ev):
        incidents.append({'frame':n,'t':round(now,2),'rule':inc['metadata']['rule_id'],'title':inc.get('title') or inc['metadata'].get('rule_name'),
                          'severity':inc.get('severity'),'objects':inc.get('detected_objects',inc.get('objects'))})
    frames.append({'n':n,'t':round(now,3),'dets':dets}); n+=1
json.dump({'video':a.video,'fps':fps,'model':paths[0],'frames':frames,'incidents':incidents},open(a.out,'w'))
print(os.path.basename(a.video),n,'frames', [(i['rule'],i['t']) for i in incidents])
