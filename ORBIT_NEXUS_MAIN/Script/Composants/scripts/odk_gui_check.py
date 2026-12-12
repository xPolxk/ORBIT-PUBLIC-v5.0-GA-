"""Real Tk widgets, fake diagnostic only; no access to the user's data."""
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from odk import gui, plan, MODES


def check():
    errors=[]; outcomes=[]
    def fake_run(*, mode, cancel, notify, **_):
        steps=plan(mode)
        for i,k in enumerate(steps):
            notify(k,'EN_COURS',i,len(steps))
            if cancel.wait(.05):
                notify(k,'ANNULE',i+1,len(steps)); return {'status':'ANNULE'}
            notify(k,'OK',i+1,len(steps))
        return {'status':'OK','steps':[{'id':k,'status':'OK','elapsed_s':0.05,'metrics':{'tests':7} if k=='tests' else {}} for k in steps], 'comparison':[{'step':'benchmark','metric':'search_s','avant':0.2,'apres':0.1,'delta':-0.1}]}
    def hook(app,w):
        app.withdraw()
        def guard(fn):
            def wrapped():
                try: fn()
                except Exception as exc: errors.append(type(exc).__name__); app.destroy()
            return wrapped
        def start():
            w['mode'].set(MODES['rapide']); w['launch'].invoke()
            assert w['running'][0] and str(w['launch']['state'])=='disabled'
            from tkinter import ttk
            style=ttk.Style(app)
            for widget in (w['combo'],w['duration']):
                assert str(widget['state'])=='disabled'
                assert style.lookup('TCombobox','fieldbackground',('disabled',))=='#292934'
            assert style.lookup('TButton','background',('disabled',))=='#292934'
            assert style.lookup('Accent.TButton','foreground',('disabled',))=='#a7a4b7'
            assert style.lookup('TCheckbutton','background',('disabled',))=='#181820'
            app.after(50,guard(wait_done))
        def wait_done():
            if w['running'][0]: app.after(50,guard(wait_done)); return
            assert 'Résultat : OK' in w['status'].get()
            assert w['tree'].set('tests','status')=='OK'
            assert str(w['show']['state'])=='normal'
            assert w['cards']['ok'].get()=='3'
            assert len(w['metrics'].get_children())==1
            assert len(w['comparisons'].get_children())==1
            assert w['tree'].set('tests','elapsed')=='0.05 s'
            outcomes.append('completed')
            w['mode'].set(MODES['kit'])
            assert w['tree'].get_children()==('odk_unit','toolkit')
            assert str(w['checkbox']['state'])=='disabled'
            assert not w['metrics'].get_children()
            assert str(w['show']['state'])=='disabled'
            w['launch'].invoke(); w['stop'].invoke()
            app.after(50,guard(wait_cancel))
        def wait_cancel():
            if w['running'][0]: app.after(50,guard(wait_cancel)); return
            assert 'Résultat : ANNULE' in w['status'].get()
            assert str(w['launch']['state'])=='normal'; outcomes.append('cancelled'); app.destroy()
        def watchdog(): errors.append('timeout'); app.destroy()
        app.after(25,guard(start)); app.after(10000,watchdog)
    with tempfile.TemporaryDirectory(prefix='odk-gui-test-') as tmp:
        gui(root=Path(tmp),runner=fake_run,test_hook=hook)
    if errors or outcomes!=['completed','cancelled']: raise RuntimeError('ODK GUI selftest failed: '+str(errors))
    print('ODK_GUI_OK')

def check_public_setup(root):
    """Native smoke for the installed public layout, without running installation."""
    from scripts.public_release.layout import MANIFEST, checked_file, digest
    root=Path(root)
    if root.name!='Composants' or root.parent.name!='Script': return False
    public=root.parent.parent
    if not (public/MANIFEST).is_file(): return False
    data=json.loads((public/MANIFEST).read_text(encoding='utf-8'))
    for name in ('Setup.exe','Script/Launchers/Splash.exe','Script/Launchers/ORBIT.exe'):
        p=checked_file(public,name)
        wanted=data['files'][name]
        if p.stat().st_size!=wanted['bytes'] or digest(p)!=wanted['sha256']:
            raise RuntimeError('Composant interface non conforme.')
    if digest(public/'Script/Launchers/Splash.exe')!='ac2561f63f5dc4857db57c56ba9cc8157c833fce3b4acb1debba565ad2a461aa':
        raise RuntimeError('Animation différente de la référence approuvée.')
    subprocess.run([str(public/'Setup.exe'),'--selftest-ui'],cwd=public,check=True,timeout=15,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    print('PUBLIC_SETUP_NATIVE_UI_OK')
    return True

if __name__=='__main__':
    if os.name=='nt': check_public_setup(Path(__file__).resolve().parents[1])
    check()

