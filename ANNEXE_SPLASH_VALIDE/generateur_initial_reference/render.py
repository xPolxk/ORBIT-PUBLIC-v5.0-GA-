from PIL import Image,ImageDraw
import math
from pathlib import Path
D=Path(__file__).parent/'frames'; D.mkdir(exist_ok=True)
W=320; S=3; C=160; A=119; B=42; ROT=math.radians(-34)
V=(129,79,225); WHITE=(247,247,251)
FPS=40; INTRO=56; LOOP=96

def xy(t):
 x,y=A*math.cos(t),B*math.sin(t)
 return (C+x*math.cos(ROT)-y*math.sin(ROT), C+x*math.sin(ROT)+y*math.cos(ROT))
def p(pt): return tuple(round(v*S) for v in pt)
def dot(d,pt,r,c):
 x,y=pt; d.ellipse((round((x-r)*S),round((y-r)*S),round((x+r)*S),round((y+r)*S)),fill=c)
def arc(d,pts,w,c):
 if len(pts)<2:return
 d.line([p(v) for v in pts],fill=c,width=round(w*S),joint='curve')
 dot(d,pts[0],w/2,c);dot(d,pts[-1],w/2,c)
def smooth(t):return t*t*(3-2*t)
def frame(idx):
 intro=idx<INTRO
 # Continuous direction and velocity at the boundary between the intro and the loop.
 phase=idx/LOOP if intro else (INTRO-1+(idx-INTRO+1))/LOOP
 theta=math.pi+.36-phase*2*math.pi
 sweep=min(2*math.pi, phase*2*math.pi) if intro else min(2*math.pi,phase*2*math.pi)
 frac=smooth(min(1,(idx+1)/34)) if intro else 1
 img=Image.new('RGBA',(W*S,W*S));d=ImageDraw.Draw(img)
 # Trail grows behind the moving moon, remains thinner and darker on its far side.
 n=max(1,int(sweep*50)); seg=[]; old=None
 for i in range(n+1):
  t=theta+sweep*(1-i/n); front=math.sin(t)>=0
  if old is not None and front!=old:
   seg.append((old,cur));cur=[cur[-1]]
  elif old is None:cur=[]
  cur.append(xy(t));old=front
 seg.append((old,cur))
 for front,pts in seg:
  if not front:arc(d,pts,6,(*V,225))
 if math.sin(theta)<0:dot(d,xy(theta),10,(*V,255))
 # O is a hollow white ring; it draws clockwise from top.
 rad=68; pts=[(C+rad*math.cos(-math.pi/2+2*math.pi*frac*j/max(1,int(frac*200))),C+rad*math.sin(-math.pi/2+2*math.pi*frac*j/max(1,int(frac*200)))) for j in range(max(1,int(frac*200))+1)]
 arc(d,pts,20,(*WHITE,255))
 for front,pts in seg:
  if front:arc(d,pts,10,(*V,255))
 if math.sin(theta)>=0:dot(d,xy(theta),10,(*V,255))
 return img.resize((W,W),Image.Resampling.LANCZOS)
# Intro includes the first complete orbit. Loop begins after 1 revolution with exact period.
INTRO=96
for i in range(INTRO+LOOP):frame(i).save(D/f'{i:03}.png',optimize=True)
