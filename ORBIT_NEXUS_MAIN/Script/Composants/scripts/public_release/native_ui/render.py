from PIL import Image,ImageDraw,ImageFont,ImageFilter
from pathlib import Path
import math
ROOT=Path(__file__).parent
A=ROOT/'assets';A.mkdir(exist_ok=True)
S=2; W,H=768,700
BG='#17171c'; PANEL='#111116'; FG='#f3f3f6'; MUTED='#b4b1bd'; SECOND='#96949f'; LINE='#38373e'; ACCENT='#9872dc'; GREEN='#a6c5b5'
FONT='/usr/share/fonts/opentype/inter/Inter-{}.otf'
def font(n,weight='Regular'): return ImageFont.truetype(FONT.format(weight),n*S)
def render(stage,p=0,checked=False,preview=False):
 im=Image.new('RGB',(W*S,H*S),BG); d=ImageDraw.Draw(im)
 def rr(b,r,fill,outline=None,width=1):d.rounded_rectangle(tuple(int(v*S) for v in b),radius=r*S,fill=fill,outline=outline,width=width*S)
 def line(points,fill=LINE,width=1):d.line([(int(x*S),int(y*S)) for x,y in points],fill=fill,width=width*S)
 def txt(x,y,t,n=14,c=FG,weight='Regular',anchor='lt'):d.text((x*S,y*S),t,font=font(n,weight),fill=c,anchor=anchor)
 def circle(x,y,r,fill=None,outline=None,width=1):d.ellipse(((x-r)*S,(y-r)*S,(x+r)*S,(y+r)*S),fill=fill,outline=outline,width=width*S)
 def logo(cx,cy,scale=1):
  circle(cx,cy,43*scale,outline=FG,width=max(1,round(9*scale)))
  ang=-.68; pts=[]
  for i in range(181):
   t=i*math.tau/180; u=67*math.cos(t)*scale;v=16*math.sin(t)*scale
   pts.append((cx+u*math.cos(ang)-v*math.sin(ang),cy+u*math.sin(ang)+v*math.cos(ang)))
  line(pts,ACCENT,max(1,round(6*scale)))
  circle(cx+46*scale,cy-36*scale,10*scale,fill=ACCENT)
 def checkbox(x,y,label,selected):
  circle(x+10,y+10,9,fill=FG if selected else None,outline=FG if selected else '#55535b')
  if selected:line([(x+5,y+10),(x+9,y+14),(x+15,y+6)],BG,2)
  txt(x+30,y+2,label,14)
 def check_icon(x,y,r=8,color=GREEN):
  circle(x,y,r,outline=color,width=1 if r<12 else 2)
  line([(x-r*.55,y),(x-r*.10,y+r*.36),(x+r*.55,y-r*.50)],color,1 if r<12 else 2)
 def button(x,y,w,label,primary=False):
  rr((x,y,x+w,y+36),18,'#323235' if primary else BG,None if primary else LINE)
  txt(x+w/2,y+18,label,13,FG,'SemiBold','mm')
 # border and title
 rr((0,0,W-1,H-1),17,BG,'#414047')
 small=Image.open(ROOT.parents[2]/'orbit/assets/orbit.png').convert('RGBA');small.thumbnail((18*S,18*S),Image.Resampling.LANCZOS);im.paste(small,(27*S-small.width//2,30*S-small.height//2),small);d=ImageDraw.Draw(im);txt(45,24,'O.R.B.I.T. — Setup',15,FG,'SemiBold')
 line([(720,30),(728,30)],MUTED);line([(739,26),(747,34)],MUTED);line([(747,26),(739,34)],MUTED)
 line([(17,63),(751,63)])
 # steps
 steps=[('1. Installation',17,115),('2. Progression',139,125),('3. Terminé',271,102)]
 for i,(label,x,w) in enumerate(steps):
  if i==stage:rr((x,83,x+w,114),15,'#252526')
  txt(x+w/2,98,label,13,FG if i==stage else MUTED,'SemiBold','mm')
 rr((17,129,751,615),6,PANEL)
 # subtle real radial glow, confined to hero
 glow=Image.new('RGBA',im.size,(0,0,0,0));gd=ImageDraw.Draw(glow)
 gd.ellipse((145*S,174*S,620*S,325*S),fill=(83,49,135,47));glow=glow.filter(ImageFilter.GaussianBlur(34*S)); im=Image.alpha_composite(im.convert('RGBA'),glow).convert('RGB');d=ImageDraw.Draw(im)
 # Approved wordmark: the orbital symbol IS the O. Preserve its aspect ratio.
 brand=Image.open(ROOT.parents[2]/'orbit/assets/wordmark_dark.png').convert('RGBA')
 brand.thumbnail((600*S,140*S),Image.Resampling.LANCZOS)
 im.paste(brand,((W*S-brand.width)//2,240*S-brand.height//2),brand);d=ImageDraw.Draw(im)
 # spaced wordmark: center and measured width
 def spaced(text,n,spacing,center,y,color,weight):
  f=font(n,weight); widths=[d.textlength(c,font=f)/S for c in text];total=sum(widths)+(len(text)-1)*spacing; x=center-total/2
  for c,w in zip(text,widths): txt(x,y+n*.78,c,n,color,weight,'ls');x+=w+spacing
 
 spaced('NEXUS 5.0',20,8,384,316,'#b5a2d9','Regular')
 if stage==0:
  txt(29,391,'Bienvenue dans O.R.B.I.T.',19,FG,'SemiBold')
  txt(29,428,'Choisissez le dossier dans lequel préparer votre application portable.',13,FG)
  txt(29,460,'Dossier de destination',13,FG,'SemiBold')
  rr((29,489,739,530),20,PANEL,'#44434c')
  if preview:txt(48,502,r'D:\Applications\ORBIT',15)
  txt(676,510,'Parcourir…',13,MUTED,'Medium','mm')
  line([(616,499),(616,520)],LINE)
  checkbox(30,545,'Créer un raccourci sur le bureau',checked)
  # shield outline
  line([(32,588),(32,583),(38,580),(44,583),(44,589),(38,594),(32,589)],GREEN)
  line([(35,587),(37,589),(41,585)],GREEN)
  txt(53,582,'Historique conservé localement sur votre ordinateur.',13,FG)
  button(669,630,82,'Installer',True)
 elif stage==1:
  txt(29,377,'Installation en cours',19,FG,'SemiBold')
  txt(29,414,'Préparation et vérification des composants…',13,FG)
  rr((29,440,739,447),3,'#36343e')
  if p:rr((29,440,29+710*p/100,447),3,ACCENT)
  i=0 if p<25 else 1 if p<75 else 2 if p<95 else 3; labels=['Préparation des fichiers','Installation du runtime','Vérification des composants','Finalisation']
  status=['Préparation des fichiers','Installation du runtime','Vérification du moteur INTELLIGENCE','Finalisation'][i]
  txt(29,459,status,13);txt(739,459,f'{p} %',13,FG,'SemiBold','rt')
  line([(29,482),(739,482)])
  for j,label in enumerate(labels):
   y=501+j*27
   if p>=[25,75,95,100][j]:check_icon(35,y+7,5);color=GREEN
   elif j==i:circle(35,y+7,5,outline=ACCENT);circle(35,y+7,2,fill=ACCENT);color=FG
   else:circle(35,y+7,5,outline=SECOND);color=MUTED
   txt(47,y,label,13,color)
  # No fake navigation while the real backend is running.
 else:
  check_icon(384,382,12)
  txt(384,414,'Installation terminée',19,FG,'SemiBold','mt')
  txt(384,455,'O.R.B.I.T. est prêt à être utilisé.',14,MUTED,'Regular','mt')
  checkbox(30,526,'Lancer O.R.B.I.T.',checked)
  txt(29,567,'Les préférences de collecte sont accessibles dans Paramètres.',13,FG)
  button(659,630,92,'Terminer',True)
 txt(17,635,'O.R.B.I.T. 5.0 NEXUS',13,MUTED)
 txt(17,678,'Préparation locale · aucune collecte pendant le Setup.',12,SECOND)
 return im
for st in (0,2):
 for chk in (False,True):render(st,checked=chk).save(A/f's{st}_{int(chk)}.png',optimize=True)
for p in range(0,101,5):render(1,p=p).save(A/f'p{p:03}.png',optimize=True)
# contact sheet based on same rendering assets, with example text in editable field
shots=[render(0,preview=True),render(1,p=65),render(2,checked=True)]
preview=Image.new('RGB',(3*W+80,H+44),'#08080b')
for i,img in enumerate(shots):preview.paste(img.resize((W,H),Image.Resampling.LANCZOS),(20+i*(W+20),22))
preview.save(ROOT/'preview.png')
