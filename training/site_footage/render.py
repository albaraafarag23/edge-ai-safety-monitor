"""Graduation video renderer: paper cards + site footage with the real detector/rule-engine replay drawn on top."""
import os as _os
ROOT=_os.path.abspath(_os.path.join(_os.path.dirname(__file__),'..','..'))
import json, subprocess, sys, os, math, numpy as np, cv2
from PIL import Image, ImageDraw, ImageFont, ImageFilter
R=ROOT+''; P=R+'/data/site_footage_2026-12-06/proxy'; F=os.environ.get('FONTS_DIR','outputs/presentation_video/fonts/')
FF=os.environ.get('FFMPEG','ffmpeg')
CFG=json.load(open(sys.argv[1])); OUT=sys.argv[2]; REPLAY=CFG['replay_dir']; PREVIEW=len(sys.argv)>3 and sys.argv[3]=='preview'
W,H,FPS=1920,1080,30; XF=12   # crossfade frames
PAPER=(236,232,223); INK=(21,19,15); MUTED=(110,104,94); RED=(214,64,43); GREEN=(46,160,90); AMBER=(232,160,32)
def font(name,size,wght=None):
    f=ImageFont.truetype(F+name,size)
    if wght:
        try: f.set_variation_by_axes([wght])
        except Exception: pass
    return f
SERIF=lambda s: font('InstrumentSerif.ttf',s); ITAL=lambda s: font('InstrumentSerif-Italic.ttf',s); SANS=lambda s,w=420: font('InterTight.ttf',s,w)
def ease(x): x=min(max(x,0),1); return 1-(1-x)**3
def text_w(d,t,f): return d.textlength(t,font=f)
def spaced(d,xy,t,f,fill,track=4):
    x,y=xy
    for ch in t: d.text((x,y),ch,font=f,fill=fill); x+=d.textlength(ch,font=f)+track
    return x
LOCAL={}  # clip -> local recording time (UTC+2), from the MOV metadata
for c,t in CFG.get('clip_times',{}).items(): LOCAL[c]=t
LABEL={'Hardhat':('Hard hat',GREEN),'NO-Hardhat':('No hard hat',RED),'Safety Vest':('Vest',GREEN),'NO-Safety Vest':('No vest',RED),
       'machinery':('Machine',AMBER),'vehicle':('Vehicle',AMBER),'person_down':('Person down',RED),'lying':('Person down',RED)}
RULE={'RULE_PPE_01':'No hard hat','RULE_PPE_02':'No safety vest','RULE_PROX_01':'Too close to machinery','RULE_POSE_01':'Person down'}
# ---------- segments ----------
class Card:
    def __init__(s,spec): s.spec=spec; s.n=int(spec['dur']*FPS)
    def frame(s,i):
        sp=s.spec; im=Image.new('RGB',(W,H),PAPER); d=ImageDraw.Draw(im); t=i/FPS; k=sp['kind']
        a=lambda delay: ease((t-delay)/0.7)
        def fade(col,al): return tuple(int(PAPER[j]+(col[j]-PAPER[j])*al) for j in range(3))
        if k=='title':
            f1=SANS(26,560); spaced(d,(140,150),sp['kicker'].upper(),f1,fade(MUTED,a(0.2)),5)
            f2=ITAL(260); y=330+int(30*(1-a(0.4))); d.text((128,y),sp['title'],font=f2,fill=fade(INK,a(0.4)))
            f3=SERIF(64); d.text((140,650),sp['sub'],font=f3,fill=fade(INK,a(1.0)))
            d.line((140,780,140+int(500*a(1.4)),780),fill=RED,width=4)
            f4=SANS(28,420); d.text((140,810),sp.get('foot',''),font=f4,fill=fade(MUTED,a(1.6)))
        elif k=='chapter':
            f1=ITAL(200); d.text((140,250),sp['num'],font=f1,fill=fade(RED,a(0.1)))
            f2=SERIF(140); y=520+int(25*(1-a(0.35))); d.text((140,y),sp['title'],font=f2,fill=fade(INK,a(0.35)))
            if sp.get('sub'): d.text((146,720),sp['sub'],font=SANS(36,400),fill=fade(MUTED,a(0.9)))
        elif k=='statement':
            f=SERIF(sp.get('size',92)); y=sp.get('y',300)
            for j,line in enumerate(sp['lines']):
                d.text((140,y+j*int(sp.get('size',92)*1.18)),line,font=(ITAL(sp.get('size',92)) if j in sp.get('italic',[]) else f),fill=fade(INK,a(0.2+0.35*j)))
            if sp.get('foot'): d.text((146,y+len(sp['lines'])*int(sp.get('size',92)*1.18)+40),sp['foot'],font=SANS(32,400),fill=fade(MUTED,a(0.4+0.35*len(sp['lines']))))
        elif k=='flow':
            d.text((140,140),sp['title'],font=SERIF(96),fill=fade(INK,a(0.1)))
            steps=sp['steps']; x0=140; gap=(W-280)//len(steps)
            for j,(h,b) in enumerate(steps):
                al=a(0.6+0.55*j); x=x0+j*gap
                d.ellipse((x,420,x+22,442),fill=fade(RED,al))
                if j<len(steps)-1: d.line((x+34,431,x+34+int((gap-50)*a(0.9+0.55*j)),431),fill=fade(INK,al*0.5),width=2)
                d.text((x,480),h,font=SERIF(56),fill=fade(INK,al))
                for m,line in enumerate(b.split('\n')): d.text((x,560+m*40),line,font=SANS(30,400),fill=fade(MUTED,al))
            if sp.get('foot'): d.text((140,860),sp['foot'],font=SANS(32,420),fill=fade(INK,a(0.8+0.55*len(steps))))
        elif k=='alertcard':
            d.text((140,120),sp['title'],font=SERIF(96),fill=fade(INK,a(0.1)))
            d.text((146,250),sp['sub'],font=SANS(34,400),fill=fade(MUTED,a(0.3)))
            # card
            cx,cy,cw,ch=140,340,1000,640; al=a(0.6)
            d.rounded_rectangle((cx,cy+int(30*(1-al)),cx+cw,cy+ch+int(30*(1-al))),radius=18,fill=fade((250,248,243),al),outline=fade((210,204,192),al),width=2)
            oy=int(30*(1-al))
            d.ellipse((cx+40,cy+52+oy,cx+60,cy+72+oy),fill=fade(RED,al))
            spaced(d,(cx+76,cy+44+oy),sp['tag'],SANS(24,600),fade(RED,al),3)
            d.text((cx+40,cy+90+oy),sp['headline'],font=SERIF(64),fill=fade(INK,al))
            d.text((cx+40,cy+175+oy),sp['when'],font=SANS(28,400),fill=fade(MUTED,al))
            spaced(d,(cx+40,cy+250+oy),'WHAT TO DO NOW',SANS(22,600),fade(MUTED,a(1.0)),3)
            for j,act in enumerate(sp['actions']):
                al2=a(1.2+0.5*j); yy=cy+300+oy+j*105
                d.text((cx+40,yy),f"{j+1}",font=ITAL(52),fill=fade(RED,al2))
                lines=wrap(d,act,SANS(30,420),cw-140)
                for m,l in enumerate(lines): d.text((cx+95,yy+8+m*38),l,font=SANS(30,420),fill=fade(INK,al2))
            if 'snap' in sp:
                sn=Image.open(sp['snap']).convert('RGB'); sw=640; sn=sn.resize((sw,int(sn.height*sw/sn.width)))
                al3=a(0.9); x=1200; y=340+int(30*(1-al3))
                if al3>0: im.paste(Image.blend(Image.new('RGB',sn.size,PAPER),sn,al3),(x,y))
                d.text((x,y+sn.height+16),sp.get('snap_caption',''),font=SANS(26,400),fill=fade(MUTED,al3))
        elif k=='results':
            d.text((140,110),sp['title'],font=SERIF(96),fill=fade(INK,a(0.1)))
            d.text((146,235),sp['sub'],font=SANS(32,400),fill=fade(MUTED,a(0.3)))
            cols=sp['rows']; x0=140; cw=(W-280)//len(cols)
            for j,(lab,before,after,unit) in enumerate(cols):
                al=a(0.7+0.4*j); x=x0+j*cw
                spaced(d,(x,380),lab.upper(),SANS(24,600),fade(MUTED,al),3)
                prog=ease((t-1.2-0.4*j)/1.2)
                val=before+(after-before)*prog
                d.text((x-6,420),f"{val:.0f}{unit}",font=SERIF(200),fill=fade(INK,al))
                d.text((x,660),f"before: {before:.0f}{unit}",font=SANS(30,400),fill=fade(MUTED,al))
                d.line((x,720,x+int((cw-80)*min(after,100)/100*al),720),fill=fade(GREEN,al),width=8)
                d.line((x,740,x+int((cw-80)*min(before,100)/100*al),740),fill=fade((190,184,172),al),width=8)
            if sp.get('foot'):
                for m,l in enumerate(sp['foot'].split('\n')): d.text((140,860+m*42),l,font=SANS(28,400),fill=fade(MUTED,a(2.2)))
        elif k=='team':
            ph=sp['photos']; al=a(0.1)
            d.text((140,90),sp['title'],font=SERIF(110),fill=fade(INK,al))
            # photo strip, slow pan
            x=140; y=280; hgt=360
            for j,p in enumerate(ph):
                img=cached(p,hgt); aj=a(0.3+0.25*j)
                if aj<=0: continue
                if x+img.width>W-140: break
                im.paste(Image.blend(Image.new('RGB',img.size,PAPER),img,aj),(x,y+int(20*(1-aj)))); x+=img.width+24
            names=sp['names']; f=SANS(46,460) if not ph else SANS(34,460)
            y0,dy=(320,96) if not ph else (680,56)
            for j,nm in enumerate(names):
                al2=a((0.5 if not ph else 1.2)+0.12*j); nc=2 if not ph else 3; col=j%nc; row=j//nc
                d.text((140+col*(820 if not ph else 560),y0+row*dy),nm,font=f,fill=fade(INK,al2))
            d.text((140,880),sp['sup'],font=SERIF(44),fill=fade(INK,a(2.4)))
            d.text((140,940),sp['uni'],font=SANS(30,400),fill=fade(MUTED,a(2.6)))
        elif k=='end':
            f2=ITAL(240); tw=text_w(d,sp['title'],f2); d.text(((W-tw)/2,330),sp['title'],font=f2,fill=fade(INK,a(0.2)))
            f3=SERIF(64); tw=text_w(d,sp['sub'],f3); d.text(((W-tw)/2,640),sp['sub'],font=f3,fill=fade(INK,a(0.8)))
            f4=SANS(28,420); tw=text_w(d,sp['foot'],f4); d.text(((W-tw)/2,760),sp['foot'],font=f4,fill=fade(MUTED,a(1.2)))
        return im
_cache={}
def cached(p,h):
    if (p,h) not in _cache:
        img=Image.open(p).convert('RGB'); _cache[(p,h)]=img.resize((int(img.width*h/img.height),h),Image.LANCZOS)
    return _cache[(p,h)]
def wrap(d,t,f,maxw):
    out=[]; cur=''
    for w_ in t.split():
        if text_w(d,(cur+' '+w_).strip(),f)<=maxw: cur=(cur+' '+w_).strip()
        else: out.append(cur); cur=w_
    return out+[cur]
class Clip:
    def __init__(s,spec):
        s.spec=spec; s.clip=spec['clip']; s.cap=cv2.VideoCapture(f"{P}/{s.clip}.mp4"); s.fps=s.cap.get(5)
        s.a=int(spec['from']*s.fps); s.n=int((spec['to']-spec['from'])*FPS); s.cap.set(1,s.a); s.last=None; s.pos=s.a
        rp=f"{REPLAY}/{s.clip}.json"; s.rep=json.load(open(rp)) if (os.path.exists(rp) and spec.get('overlay',True)) else None
        s.inc=[x for x in (s.rep['incidents'] if s.rep else []) if x['rule'] in RULE and x['rule'] in spec.get('rules',RULE) and spec['from']<=x['t']<spec['to']+0.01]
    def frame(s,i):
        k=s.a+int(i*s.fps/FPS)
        while s.pos<=k:
            ok,f=s.cap.read(); s.pos+=1
            if ok: s.last=f
        f=s.last; 
        if f.shape[1]!=W: # portrait -> centred on blurred fill
            bg=cv2.GaussianBlur(cv2.resize(f,(W,int(W*f.shape[0]/f.shape[1])))[:H],(0,0),30); fg=cv2.resize(f,(int(H*f.shape[1]/f.shape[0]),H))
            bg=bg if bg.shape[0]==H else cv2.resize(bg,(W,H)); x=(W-fg.shape[1])//2; bg[:,x:x+fg.shape[1]]=fg; f=bg
        im=Image.fromarray(cv2.cvtColor(f,cv2.COLOR_BGR2RGB)); t=i/FPS; tc=s.spec['from']+t
        d=ImageDraw.Draw(im,'RGBA')
        if s.rep:
            fr=s.rep['frames'][min(k,len(s.rep['frames'])-1)]
            for det in fr['dets']:
                lab=LABEL.get(det['class_name'])
                x1,y1,x2,y2=det['bbox']
                if det['class_name']=='Person':
                    if s.spec.get('people',True): d.rectangle((x1,y1,x2,y2),outline=(255,255,255,150),width=2)
                    continue
                if not lab: continue
                name,col=lab; wid=4 if col==RED else 3
                d.rectangle((x1,y1,x2,y2),outline=col+(255,),width=wid)
                f_=SANS(24,560); tw=text_w(d,name,f_)
                ty=y1-34 if y1>40 else y2+4
                d.rectangle((x1,ty,x1+tw+20,ty+32),fill=col+(235,)); d.text((x1+10,ty+2),name,font=f_,fill=(255,255,255) if col!=AMBER else INK)
        # top-left chip
        f1=SANS(24,560); chip=f"SITESENTRY   ·   6 DEC   ·   {LOCAL.get(s.clip,'')}"
        if s.rep: d.rounded_rectangle((40,40,40+text_w(d,chip,f1)+70,88),radius=24,fill=(21,19,15,170))
        if s.rep:
            blink=(int(tc*2)%2==0); d.ellipse((60,56,76,72),fill=(RED+(255,)) if blink else (RED+(110,)))
            d.text((88,51),chip,font=f1,fill=(255,255,255))
        # caption lower-left
        cap=s.spec.get('caption')
        if cap:
            al=ease(t/0.6)*(1-ease((t-(s.n/FPS-0.6))/0.6))
            g=Image.new('RGBA',(W,300),(0,0,0,0)); gd=ImageDraw.Draw(g)
            for yy in range(300): gd.line((0,yy,W,yy),fill=(0,0,0,int(150*yy/300*al)))
            im.paste(g,(0,H-300),g); d=ImageDraw.Draw(im,'RGBA')
            d.text((80,H-170),cap[0],font=SERIF(64),fill=(255,255,255,int(255*al)))
            if len(cap)>1: d.text((84,H-90),cap[1],font=SANS(30,420),fill=(235,232,223,int(255*al)))
        # alert banners (real rule-engine incidents)
        shown=[x for x in s.inc if 0<=tc-x['t']<s.spec.get('alert_hold',4.0)]
        for j,x in enumerate(shown[-2:]):
            al=ease((tc-x['t'])/0.35); bx=W-40-620+int(60*(1-al)); by=40+j*118
            d.rounded_rectangle((bx,by,bx+620,by+100),radius=14,fill=(214,64,43,int(240*al)))
            d.text((bx+28,by+12),'ALERT  ·  '+f"{int(x['t'])//60}:{int(x['t'])%60:02d}",font=SANS(22,600),fill=(255,255,255,int(220*al)))
            d.text((bx+26,by+38),RULE[x['rule']],font=SERIF(48),fill=(255,255,255,int(255*al)))
        for note in s.spec.get('notes',[]):   # timed note, e.g. person-down rule explanation
            if note['at']<=tc<note['to']:
                al=ease((tc-note['at'])/0.4); bx=W-40-620; by=40
                d.rounded_rectangle((bx,by,bx+620,by+100),radius=14,fill=(21,19,15,int(200*al)))
                d.text((bx+28,by+12),note['k'],font=SANS(22,600),fill=(255,255,255,int(220*al)))
                d.text((bx+26,by+38),note['t'],font=SERIF(48),fill=(255,255,255,int(255*al)))
        return im
segs=[Card(s) if s['type']=='card' else Clip(s) for s in CFG['segments']]
starts=[]; t=0
for s in segs: starts.append(t); t+=s.n-XF
total=t+XF
print('duration',round(total/FPS,1),'s', flush=True)
if PREVIEW:   # contact frames only
    outs=[]
    for s,st in zip(segs,starts):
        for q in (0.3,0.85):
            outs.append(np.array(s.frame(int(s.n*q)).resize((480,270))))
    rows=[np.hstack(outs[i:i+4]) for i in range(0,len(outs)-len(outs)%4,4)]
    Image.fromarray(np.vstack(rows)).save(OUT); sys.exit()
proc=subprocess.Popen([FF,'-y','-loglevel','error','-f','rawvideo','-pix_fmt','rgb24','-s',f'{W}x{H}','-r',str(FPS),'-i','-',
                       '-c:v','libx264','-preset','medium','-crf','17','-pix_fmt','yuv420p','-movflags','+faststart',OUT],stdin=subprocess.PIPE)
for g in range(total):
    act=[(s,g-st) for s,st in zip(segs,starts) if 0<=g-st<s.n]
    if len(act)==1: im=act[0][0].frame(act[0][1])
    else:
        (s1,i1),(s2,i2)=act[:2]; a=i2/XF; im=Image.blend(s1.frame(i1),s2.frame(i2),a)
    proc.stdin.write(np.asarray(im,dtype=np.uint8).tobytes())
    if g%300==0: print(g,'/',total,flush=True)
proc.stdin.close(); proc.wait(); print('wrote',OUT)
json.dump([{'clip':getattr(s,'clip',None),'from':s.spec.get('from'),'start_s':st/FPS,'n':s.n} for s,st in zip(segs,starts)],open(OUT+'.timeline.json','w'))
