"""Ambient site audio under the clips (quiet, faded), silence under cards; muxed onto the rendered video."""
import os as _os
ROOT=_os.path.abspath(_os.path.join(_os.path.dirname(__file__),'..','..'))
import json,subprocess,sys,os,numpy as np
FF=os.environ.get('FFMPEG','ffmpeg'); P=ROOT+'/data/site_footage_2026-12-06/proxy'
video,out=sys.argv[1],sys.argv[2]; tl=json.load(open(video+'.timeline.json')); SR=48000
total=tl[-1]['start_s']+tl[-1]['n']/30; mix=np.zeros((int(total*SR)+SR,2),np.float32)
for s in tl:
    if not s['clip']: continue
    dur=s['n']/30
    raw=subprocess.run([FF,'-loglevel','error','-ss',str(s['from']),'-t',str(dur),'-i',f"{P}/{s['clip']}.mp4",'-vn','-ac','2','-ar',str(SR),'-f','f32le','-'],capture_output=True).stdout
    a=np.frombuffer(raw,np.float32).reshape(-1,2).copy()
    if not len(a): continue
    rms=np.sqrt((a**2).mean())+1e-6; a*=min(0.05/rms,4.0)          # even, quiet level (~-26 dBFS)
    f=int(0.4*SR); ramp=np.linspace(0,1,min(f,len(a)//2))[:,None]; a[:len(ramp)]*=ramp; a[-len(ramp):]*=ramp[::-1]
    i=int(s['start_s']*SR); mix[i:i+len(a)]+=a[:len(mix)-i]
mix=np.clip(mix,-0.9,0.9)
p=subprocess.run([FF,'-y','-loglevel','error','-i',video,'-f','f32le','-ar',str(SR),'-ac','2','-i','-','-map','0:v','-map','1:a','-c:v','copy','-c:a','aac','-b:a','192k','-shortest','-movflags','+faststart',out],input=mix.tobytes())
print('ok' if p.returncode==0 else 'fail')
