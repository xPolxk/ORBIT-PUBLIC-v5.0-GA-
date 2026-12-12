"""O.R.B.I.T. setup wizard. Run through Setup.exe on Windows or --preview locally."""
import os
import json
import sys
import time
import queue
import threading
import subprocess
import re
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.public_release.layout import MANIFEST, create_destination, publish_launcher

BG='#17171d'; PANEL='#111116'; FG='#f3f3f6'; MUTED='#b5b1c2'; ACCENT='#9872dc'; GREEN='#a6c5b5'

def python_console(public=None):
    bundled=public/'Script/Python/python.exe' if public is not None else None
    path=bundled if bundled is not None and bundled.is_file() else Path(sys.executable)
    if path.name.casefold()=='pythonw.exe': path=path.with_name('python.exe')
    if not path.is_file(): raise RuntimeError('Python console introuvable.')
    return path

def backend_env(public):
    env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8',PYTHONUNBUFFERED='1',PYTHONNOUSERSITE='1')
    for k in list(env):
        if k.upper().startswith(('PIP_', 'PYTHONPATH', 'PYTHONHOME', 'PYTHONUSERBASE')): env.pop(k,None)
    env['PIP_CONFIG_FILE']=os.devnull
    wheels=public/'Script/Wheels'
    if wheels.is_dir(): env.update(PIP_NO_INDEX='1',PIP_FIND_LINKS=wheels.resolve().as_uri())
    return env

def setup_args(public):
    root=public/'Script/Composants'
    seed=public/'Script/RuntimeSeed'
    mode=['--modular']
    if seed.is_dir() and not (root/'ORBIT_RUNTIME').exists():
        # create_destination has already verified the full inventory. Never select
        # a runtime copied separately into an unlisted directory.
        from scripts.setup_modular import EXE
        from scripts.rd_modulaire import payload
        data=json.loads((public/MANIFEST).read_text(encoding='utf-8'))
        required={'Script/RuntimeSeed/'+EXE,'Script/RuntimeSeed/'+payload.RUNTIME}
        if not required<=set(data.get('files',{})): raise ValueError('Runtime non déclaré dans le manifeste public.')
        mode=['--reuse-runtime',str(seed)]
    return [python_console(public),'-X','utf8',root/'scripts/setup_auto.py','--fresh',*mode,'--tidy']

def install(source,dest,emit,*,runner=None):
    dest=create_destination(source,dest,lambda label,n,total:emit('copy',label,n,total))
    root=dest/'Script/Composants'; emit('backend','Préparation et vérification des composants',0,7)
    if runner is None:
        from scripts.odk_core.process import execute
        def line(value):
            m=re.match(r'^\[(\d+)/7 étapes\] (.+?) : (EN_COURS|OK|ECHEC)',value)
            if m: emit('backend',m[2],max(0,int(m[1])-(m[3]!='OK')),7)
        def runner():
            return execute(setup_args(dest),root,backend_env(dest),2400,threading.Event(),on_line=line)
    status,rc,raw,_=runner()
    if status!='OK' or rc!=0: raise RuntimeError('Préparation non terminée : '+status+' (code '+str(rc)+'). Consultez les rapports SETUP locaux.')
    emit('backend','Vérification finale et activation',7,7)
    # setup_auto verifies the native candidate; additionally require the internal executable.
    return dest,publish_launcher(dest)

def run_odk(public):
    from tkinter import messagebox, Tk
    import tkinter as tk
    app=Tk();app.withdraw()
    if not (public/'ORBIT.exe').is_file(): messagebox.showwarning('O.R.B.I.T.','Lancez d’abord Setup.exe.');app.destroy();return 1
    app.destroy()
    # Separate console-free process; existing ODK owns its preparation and diagnostics.
    root=public/'Script/Composants'; log=root/'ODK_LOCAL.log'
    try:
        if log.exists():
            from scripts.odk_core.bundle import ordinary
            if not ordinary(log): raise OSError('Journal non ordinaire.')
        with log.open('wb') as stream:
            rc=subprocess.call([str(python_console(public)),'-X','utf8',str(root/'scripts/odk_entry.py')],cwd=root,env=backend_env(public),stdout=stream,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if rc:
            app=Tk();app.withdraw();messagebox.showerror('O.R.B.I.T.','ODK n’a pas pu démarrer. Consultez Script/Composants/ODK_LOCAL.log (privé).');app.destroy()
        return rc
    except (OSError,ValueError,RuntimeError) as exc:
        app=Tk();app.withdraw();messagebox.showerror('O.R.B.I.T.',str(exc));app.destroy();return 1

class Wizard:
    def __init__(self, source, preview=False):
        import tkinter as tk
        from tkinter import ttk, filedialog, messagebox
        self.tk,self.ttk,self.dialog,self.message=tk,ttk,filedialog,messagebox
        self.source=source;self.preview=preview;self.root=tk.Tk(); self.root.title('O.R.B.I.T. — Setup');self.root.geometry('680x600');self.root.minsize(630,570);self.root.configure(bg=BG)
        try: self.root.iconbitmap(str(ROOT/'orbit/assets/orbit.ico'))
        except tk.TclError: pass
        self.root.protocol('WM_DELETE_WINDOW',self.cancel);self.events=queue.Queue();self.running=False;self.finished=False;self.dest=source;self.start_time=0
        self.path=tk.StringVar(value=str(source)); self.shortcut=tk.BooleanVar(value=False);self.launch=tk.BooleanVar(value=True)
        style=ttk.Style(self.root);style.theme_use('clam');style.configure('TButton',font=('Segoe UI',10),padding=(14,9),background='#2e2e39',foreground=FG,bordercolor='#4a4655',lightcolor='#2e2e39',darkcolor='#2e2e39');style.map('TButton',background=[('active','#514468'),('disabled','#222229')]);style.configure('Accent.TButton',background='#7958bd',foreground='white');style.map('Accent.TButton',background=[('active','#9670d8')]);style.configure('TCheckbutton',background=PANEL,foreground=FG,indicatorbackground='#292936',font=('Segoe UI',10));style.map('TCheckbutton',background=[('active',PANEL)],foreground=[('active',FG)]);style.configure('Horizontal.TProgressbar',background=ACCENT,troughcolor='#35323e',borderwidth=0,lightcolor=ACCENT,darkcolor=ACCENT)
        self.shell=tk.Frame(self.root,bg=BG,padx=22,pady=16);self.shell.pack(fill='both',expand=True)
        self.steps=tk.Frame(self.shell,bg=BG);self.steps.pack(fill='x',pady=(0,12)); self.step_labels=[]
        for i,label in enumerate(('1. Installation','2. Progression','3. Terminé')):
            item=tk.Label(self.steps,text=label,font=('Segoe UI',11,'bold'),bg='#262631',fg=MUTED,pady=10);item.pack(side='left',fill='x',expand=True,padx=2);self.step_labels.append(item)
        self.panel=tk.Frame(self.shell,bg=PANEL,padx=23,pady=14);self.panel.pack(fill='both',expand=True)
        self.banner=tk.Canvas(self.panel,height=113,bg=PANEL,highlightthickness=0);self.banner.pack(fill='x');self.banner.bind('<Configure>',self.draw_banner)
        self.body=tk.Frame(self.panel,bg=PANEL);self.body.pack(fill='both',expand=True)
        self.footer=tk.Frame(self.shell,bg=BG);self.footer.pack(fill='x',pady=(14,0));self.stage=0;self.show(0)
    def draw_banner(self,event=None):
        c=self.banner;c.delete('all');w=c.winfo_width();cx=w/2
        for i in range(18,0,-1):
            f=(18-i)/18;color='#%02x%02x%02x'%(int(17+19*f),int(17+8*f),int(22+40*f));c.create_oval(cx-i*15,55-i*3,cx+i*15,55+i*3,fill=color,outline='')
        x=cx-145;y=47;c.create_oval(x-20,y-20,x+20,y+20,outline=FG,width=5)
        import math
        points=[]
        for i in range(81):
            a=i*math.tau/80;px=35*math.cos(a);py=10*math.sin(a);ang=-.68;points.extend((x+px*math.cos(ang)-py*math.sin(ang),y+px*math.sin(ang)+py*math.cos(ang)))
        c.create_line(*points,fill=ACCENT,width=3,smooth=True);c.create_oval(x+19,y-22,x+29,y-12,fill=ACCENT,outline='');c.create_text(cx+30,y,text='O.R.B.I.T.',font=('Segoe UI',36,'bold'),fill=FG);c.create_text(cx,91,text='N E X U S   5 . 0',font=('Segoe UI',11),fill='#b5a2d9')
    def label(self,text,*,size=11,color=FG,bold=False,parent=None):
        return self.tk.Label(parent or self.body,text=text,bg=PANEL,fg=color,font=('Segoe UI',size,'bold' if bold else 'normal'),anchor='w',justify='left',wraplength=550)
    def show(self,stage):
        self.stage=stage;tk=self.tk;ttk=self.ttk
        for frame in (self.body,self.footer):
            for widget in frame.winfo_children(): widget.destroy()
        for i,label in enumerate(self.step_labels): label.configure(bg='#7958bd' if i==stage else '#262631',fg=FG if i==stage else MUTED)
        def line(text,**kw): self.label(text,**kw).pack(anchor='w',fill='x',pady=(0,8))
        def foot(text,cmd,accent=False): ttk.Button(self.footer,text=text,command=cmd,style='Accent.TButton' if accent else 'TButton').pack(side='right',padx=(8,0))
        tk.Label(self.footer,text='O.R.B.I.T. 5.0 NEXUS',bg=BG,fg=MUTED,font=('Segoe UI',10)).pack(side='left')
        if stage==0:
            line('Bienvenue dans O.R.B.I.T.',size=22,bold=True);line('Choisissez le dossier dans lequel préparer votre application portable.',color=MUTED);line('Dossier de destination',bold=True)
            row=tk.Frame(self.body,bg=PANEL);row.pack(fill='x',pady=(0,14));entry=tk.Entry(row,textvariable=self.path,bg='#262631',fg=FG,insertbackground=FG,font=('Segoe UI',11),relief='flat');entry.pack(side='left',fill='x',expand=True,ipady=8);ttk.Button(row,text='Parcourir…',command=self.browse).pack(side='right',padx=(8,0))
            ttk.Checkbutton(self.body,text='Créer un raccourci sur le bureau',variable=self.shortcut).pack(anchor='w',pady=7)
            line('✓  Historique conservé localement sur votre ordinateur.',color=GREEN);line('Le dossier AppData existant est conservé. Aucune collecte n’est déclenchée par le SETUP.',color=MUTED,size=10)
            foot('Installer',self.begin,True);foot('Annuler',self.cancel)
        elif stage==1:
            line('Installation en cours',size=22,bold=True);line('Préparation et vérification des composants…',color=MUTED)
            self.progress=ttk.Progressbar(self.body,maximum=100,mode='determinate');self.progress.pack(fill='x',pady=(6,12));status_row=tk.Frame(self.body,bg=PANEL);status_row.pack(fill='x');self.status=self.label('Vérification de la distribution',parent=status_row);self.status.pack(side='left',fill='x',expand=True);self.percent=self.label('0 %',bold=True,parent=status_row);self.percent.pack(side='right');self.elapsed=self.label('00:00 écoulées',color=MUTED);self.elapsed.pack(anchor='w',pady=(6,14))
            self.rows=[]
            for text in ('Préparation des fichiers','Installation du runtime','Vérification des composants','Finalisation'):
                x=self.label('○  '+text,color=MUTED);x.pack(anchor='w',pady=4);self.rows.append(x)
            self.cancel_button=ttk.Button(self.footer,text='Fermer',state='disabled');self.cancel_button.pack(side='right')
        else:
            self.label('✓',size=36,color=GREEN,bold=True).pack(anchor='center');self.label('Installation terminée',size=22,bold=True).pack(anchor='center',pady=8);self.label('O.R.B.I.T. est prêt à être utilisé.',color=MUTED).pack(anchor='center',pady=10)
            ttk.Checkbutton(self.body,text='Lancer O.R.B.I.T.',variable=self.launch).pack(anchor='w',pady=(16,8));line('Les préférences de collecte sont accessibles dans Paramètres.',color=MUTED,size=10);foot('Terminer',self.complete,True)
    def browse(self):
        folder=self.dialog.askdirectory(initialdir=str(self.source.parent),title='Choisir le dossier parent')
        if folder: self.path.set(str(Path(folder)/'ORBIT'))
    def begin(self):
        if self.preview: self.show(1);return
        if os.name!='nt' or sys.version_info<(3,11): self.message.showerror('O.R.B.I.T.','Windows x64 et Python 3.11+ avec Tk sont nécessaires à cette livraison de test.');return
        if not self.path.get().strip() or not Path(self.path.get()).is_absolute():self.message.showerror('O.R.B.I.T.','Indiquez un dossier absolu.');return
        self.running=True;self.start_time=time.monotonic();self.show(1);destination=Path(self.path.get());shortcut=self.shortcut.get()
        def work():
            try:
                dest,exe=install(self.source,destination,lambda *args:self.events.put(args));warning=None
                if shortcut:
                    try: create_shortcut(exe)
                    except Exception: warning='Installation terminée ; raccourci non créé.'
                self.events.put(('success',dest,warning))
            except Exception as exc: self.events.put(('error',str(exc)))
        threading.Thread(target=work,daemon=False).start();self.root.after(100,self.poll)
    def poll(self):
        sec=int(time.monotonic()-self.start_time);self.elapsed.configure(text=f'{sec//60:02d}:{sec%60:02d} écoulées')
        while not self.events.empty():
            data=self.events.get();kind=data[0]
            if kind=='success':
                self.running=False;self.finished=True;self.dest=data[1];self.show(2)
                if data[2]:self.message.showwarning('O.R.B.I.T.',data[2]);return
                return
            if kind=='error':
                self.running=False;self.status.configure(text='Installation interrompue : aucun succès déclaré',fg='#f0a2a2');self.cancel_button.configure(state='normal',command=self.cancel)
                self.error_detail=data[1];self.ttk.Button(self.footer,text='Détails techniques',command=lambda:self.message.showerror('O.R.B.I.T. — Détails techniques',self.error_detail)).pack(side='right',padx=8);self.message.showerror('O.R.B.I.T.','La préparation n’a pas abouti. Consultez les détails techniques.');return
            _,label,n,total=data;self.status.configure(text=label)
            if kind=='copy': value=min(22,5+17*n/max(1,total));done=0
            else: value=25+70*n/7;done=1+int(n>=5)+int(n>=7)
            self.progress['value']=max(self.progress['value'],value);self.percent.configure(text=f"{int(self.progress['value'])} % des étapes")
            for i,text in enumerate(('Préparation des fichiers','Installation du runtime','Vérification des composants','Finalisation')):
                self.rows[i].configure(text=('✓  ' if i<done else '○  ')+text,fg=GREEN if i<done else MUTED)
        if self.running:self.root.after(120,self.poll)
    def cancel(self):
        if self.running: return # Do not terminate an atomic runtime activation mid-flight.
        self.root.destroy()
    def complete(self):
        if self.finished and self.launch.get():
            try: os.startfile(str(self.dest/'ORBIT.exe'))
            except OSError as exc: self.message.showerror('O.R.B.I.T.',str(exc));return
        self.root.destroy()

def create_shortcut(exe):
    # User opted in. Use Windows Shell COM via existing pywin32 if available in build venv.
    root=exe.parent/'Script/Composants';python=root/'.build-venv/Scripts/python.exe'
    code='import sys,win32com.client; from pathlib import Path; s=win32com.client.Dispatch("WScript.Shell"); p=Path(s.SpecialFolders("Desktop"))/"ORBIT.lnk"; assert not p.exists(), "Raccourci existant"; l=s.CreateShortcut(str(p)); l.TargetPath=sys.argv[1]; l.WorkingDirectory=str(Path(sys.argv[1]).parent); l.Save()'
    subprocess.run([str(python if python.is_file() else python_console()),'-I','-c',code,str(exe)],check=True,timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

def native_install(public, destination, shortcut=False):
    """Private stdout protocol to the native Setup UI; never starts collection."""
    def send(kind, **fields):
        print(json.dumps({'kind':kind,**fields},ensure_ascii=True),flush=True)
    try:
        if os.name!='nt' or sys.version_info<(3,11): raise RuntimeError('Windows x64 et Python 3.11+ sont nécessaires.')
        if not Path(destination).is_absolute(): raise ValueError('Dossier absolu requis.')
        dest,exe=install(public,Path(destination),lambda kind,label,n,total:send(kind,label=label,n=n,total=total))
        warning=''
        if shortcut:
            try:create_shortcut(exe)
            except Exception:warning='Installation terminée ; raccourci non créé.'
        send('success',dest=str(dest),warning=warning);return 0
    except Exception as exc:
        send('error',label=str(exc));return 1

def main():
    public=ROOT.parent.parent
    if '--native-install' in sys.argv:
        index=sys.argv.index('--native-install')
        return native_install(public,sys.argv[index+1], '--shortcut' in sys.argv[index+2:])
    if '--odk' in sys.argv:return run_odk(public)
    preview='--preview' in sys.argv or '--selftest-ui' in sys.argv
    wizard=Wizard(public,preview)
    if '--selftest-ui' in sys.argv:
        for stage in range(3): wizard.show(stage);wizard.root.update_idletasks();wizard.root.update();assert wizard.stage==stage
        wizard.root.destroy();print('PUBLIC_SETUP_UI_OK');return 0
    wizard.root.mainloop();return 0
if __name__=='__main__':sys.exit(main())
