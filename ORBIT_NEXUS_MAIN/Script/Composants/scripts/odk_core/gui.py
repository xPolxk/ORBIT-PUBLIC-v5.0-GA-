"""Developer Kit UI: native Tk, no periodic work while idle."""
import os, threading, time, queue
from .config import MODES, LABELS, VERSION, REPORT
from .plan import plan
from .bundle import FOLDER, SHARE, report_folder
from .dashboard import COMPARISON_HELP
from .dashboard import MODE_HELP, METRIC_LABELS, format_metric, step_summary, comparison_rows, load_reference
from .report import version_of_app, compare_reports


def display_state(kind,state):
    if kind in ('tests','privacy','odk_unit') and state=='NON_EXECUTE': return 'Partiel / non exécuté'
    return {'NON_EXECUTE':'Non exécuté','EN_COURS':'En cours','ECHEC':'Échec','ANNULE':'Annulé','DELAI_DEPASSE':'Délai dépassé'}.get(state,state)


def gui(*, root, runner, test_hook=None):
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog
    app=tk.Tk(); app.title(f'ODK {VERSION} | ORBIT Developer Kit'); app.geometry('980x720'); app.minsize(760,610)
    bg='#181820'; surface='#242430'; muted='#b5b1c2'; text='#f2effa'; accent='#7958bd'
    app.configure(bg=bg); style=ttk.Style(app); style.theme_use('clam')
    style.configure('.',background=bg,foreground=text,font=('Segoe UI',10))
    style.configure('TFrame',background=bg); style.configure('TLabel',background=bg)
    style.configure('Muted.TLabel',foreground=muted); style.configure('Card.TFrame',background=surface)
    style.configure('Card.TLabel',background=surface,foreground=muted)
    style.configure('Value.TLabel',background=surface,foreground=text,font=('Segoe UI',23,'bold'))
    style.configure('TButton',padding=(12,8),background='#30303e',foreground=text,bordercolor='#525268',lightcolor='#30303e',darkcolor='#30303e')
    style.configure('Accent.TButton',background=accent,foreground='white')
    for name in ('TButton','Accent.TButton'):
        style.map(name,background=[('disabled','#292934'),('pressed','#544479'),('active','#68549c')],foreground=[('disabled','#a7a4b7'),('!disabled','#fff')],lightcolor=[('disabled','#292934')],darkcolor=[('disabled','#292934')])
    style.configure('TCombobox',fieldbackground='#292936',background='#363346',foreground=text,arrowcolor=text,bordercolor='#555169',lightcolor='#292936',darkcolor='#292936',selectbackground='#564778',selectforeground='#fff')
    style.map('TCombobox',fieldbackground=[('disabled','#292934'),('readonly','#292936')],foreground=[('disabled',muted),('readonly',text)],background=[('disabled','#292934'),('readonly','#363346')],arrowcolor=[('disabled','#a7a4b7'),('!disabled',text)],selectbackground=[('readonly','#292936')],selectforeground=[('readonly',text)])
    style.configure('TCheckbutton',background=bg,foreground=text,indicatorbackground='#292936',indicatorforeground='#e6dfff',lightcolor='#292936',darkcolor='#292936')
    style.map('TCheckbutton',background=[('disabled',bg),('active','#292936')],foreground=[('disabled','#a7a4b7'),('!disabled',text)],indicatorbackground=[('disabled','#383744'),('selected',accent),('!selected','#292936')])
    app.option_add('*TCombobox*Listbox.background','#292936'); app.option_add('*TCombobox*Listbox.foreground',text); app.option_add('*TCombobox*Listbox.selectBackground','#564778'); app.option_add('*TCombobox*Listbox.selectForeground','#fff')
    style.configure('Treeview',background=surface,fieldbackground=surface,foreground=text,rowheight=29,borderwidth=1,bordercolor='#444052',lightcolor=surface,darkcolor=surface)
    style.map('Treeview',background=[('selected','#484064')],foreground=[('selected','#fff')])
    style.configure('Treeview.Heading',background='#373345',foreground='white',padding=6,relief='flat')
    style.configure('Horizontal.TProgressbar',background='#a08ae8',troughcolor='#302e3a',borderwidth=0,bordercolor='#444052',lightcolor='#a08ae8',darkcolor='#a08ae8')
    style.configure('Vertical.TScrollbar',background='#494457',troughcolor=surface,bordercolor=surface,lightcolor='#494457',darkcolor='#494457',arrowcolor=muted,width=12)
    style.configure('TNotebook',background=bg,borderwidth=1,bordercolor='#444052',lightcolor='#444052',darkcolor='#444052',tabmargins=(0,0,0,0)); style.configure('TNotebook.Tab',padding=(16,8),background=surface,foreground=muted,bordercolor='#444052',lightcolor=surface,darkcolor=surface)
    style.map('TNotebook.Tab',background=[('selected','#40364f')],foreground=[('selected',text)])
    panel=ttk.Frame(app,padding=20); panel.pack(fill='both',expand=True)
    header=ttk.Frame(panel); header.pack(fill='x')
    ttk.Label(header,text='ODK',font=('Segoe UI',27,'bold'),foreground='#b9a2ff').pack(side='left')
    title=ttk.Frame(header); title.pack(side='left',padx=14)
    ttk.Label(title,text='Developer Kit',font=('Segoe UI',16,'bold')).pack(anchor='w')
    try: version=version_of_app(root)
    except (OSError,ValueError,SyntaxError): version='non identifié'
    ttk.Label(title,text=f'ODK {VERSION}  /  ORBIT {version}',style='Muted.TLabel').pack(anchor='w')
    ttk.Label(header,text='DIAGNOSTICS LOCAUX',style='Muted.TLabel').pack(side='right')
    cards=ttk.Frame(panel); cards.pack(fill='x',pady=(14,12))
    variables={key:tk.StringVar(value='—') for key in ('ok','partial','fail','elapsed')}
    for i,(key,label) in enumerate((('ok','Contrôles réussis'),('partial','Non exécutés / partiels'),('fail','Échecs / délais'),('elapsed','Temps écoulé'))):
        cards.columnconfigure(i,weight=1,uniform='card'); card=ttk.Frame(cards,style='Card.TFrame',padding=(12,8)); card.grid(row=0,column=i,sticky='nsew',padx=(0,8 if i<3 else 0))
        ttk.Label(card,text=label,style='Card.TLabel').pack(anchor='w'); ttk.Label(card,textvariable=variables[key],style='Value.TLabel').pack(anchor='w')
    mode=tk.StringVar(value=MODES['complet']); hours=tk.StringVar(value='1'); history=tk.BooleanVar(value=False)
    row=ttk.Frame(panel); row.pack(fill='x'); ttk.Label(row,text='Campagne').pack(side='left')
    combo=ttk.Combobox(row,textvariable=mode,values=list(MODES.values()),state='readonly',width=39); combo.pack(side='left',padx=10)
    ttk.Label(row,text='h').pack(side='right'); duration=ttk.Combobox(row,textvariable=hours,values=['1','6','24','72'],state='disabled',width=4); duration.pack(side='right')
    ttk.Label(row,text='Durée réelle',style='Muted.TLabel').pack(side='right',padx=8)
    help_text=tk.StringVar(); ttk.Label(panel,textvariable=help_text,style='Muted.TLabel',wraplength=690).pack(anchor='w',pady=(5,0))
    checkbox=ttk.Checkbutton(panel,text='Valider aussi mon historique sur une copie locale (ORBIT fermé)',variable=history); checkbox.pack(anchor='w',pady=6)
    tabs=ttk.Notebook(panel); tabs.pack(fill='both',expand=True)
    controls=ttk.Frame(tabs,padding=(0,5)); details=ttk.Frame(tabs,padding=8); compare=ttk.Frame(tabs,padding=8)
    tabs.add(controls,text='Contrôles'); tabs.add(details,text='Mesures'); tabs.add(compare,text='Comparaison')
    def make_tree(parent, columns, headings, widths):
        frame=ttk.Frame(parent); frame.pack(fill='both',expand=True)
        t=ttk.Treeview(frame,columns=columns,show='headings',height=6)
        for k,h,w in zip(columns,headings,widths): t.heading(k,text=h); t.column(k,width=w,minwidth=60,stretch=k==columns[0])
        scroll=ttk.Scrollbar(frame,orient='vertical',command=t.yview); t.configure(yscrollcommand=scroll.set); scroll.pack(side='right',fill='y'); t.pack(fill='both',expand=True)
        return t
    tree=make_tree(controls,('step','status','elapsed'),('Contrôle','Résultat','Durée'),(420,165,90))
    for state,color in [('OK','#a2e3bf'),('NON_EXECUTE','#f0c687'),('ECHEC','#f0a2a2'),('DELAI_DEPASSE','#f0a2a2'),('ANNULE',muted),('EN_COURS','#c6b3ff')]: tree.tag_configure(state,foreground=color)
    detail_text=tk.StringVar(value='Sélectionne un contrôle pour consulter ses mesures après le diagnostic.')
    ttk.Label(controls,textvariable=detail_text,style='Muted.TLabel',wraplength=650).pack(anchor='w',pady=(6,0))
    metrics=make_tree(details,('step','metric','value'),('Contrôle','Mesure','Valeur'),(260,260,125))
    compare_bar=ttk.Frame(compare); compare_bar.pack(fill='x',pady=(0,5))
    comparison_note=tk.StringVar(value='Aucune campagne terminée.'); ttk.Label(compare_bar,textvariable=comparison_note,style='Muted.TLabel',wraplength=470).pack(side='left',fill='x',expand=True)
    reference_button=ttk.Button(compare_bar,text='Comparer à un rapport…',state='disabled'); reference_button.pack(side='right')
    comparisons=make_tree(compare,('step','metric','before','after','delta'),('Contrôle','Mesure','Avant','Après','Écart'),(200,190,92,92,92))
    # Reserve footer space first, even at minimum window size.
    tabs.pack_forget(); footer=ttk.Frame(panel); footer.pack(side='bottom',fill='x'); tabs.pack(fill='both',expand=True)
    progress=ttk.Progressbar(footer,mode='determinate'); progress.pack(fill='x',pady=(12,6))
    status=tk.StringVar(value='Prêt. SETUP_EXE est nécessaire pour les contrôles Qt et EXE.'); ttk.Label(footer,textvariable=status,wraplength=690).pack(anchor='w')
    buttons=ttk.Frame(footer); buttons.pack(fill='x',pady=(10,0)); cancellation=threading.Event(); running=[False]; latest=[None]; events=queue.Queue(); started=[0.0]; states={}
    def selected_mode(): return next(k for k,v in MODES.items() if v==mode.get())
    def update_mode(*_):
        selected=selected_mode(); help_text.set(MODE_HELP[selected]); duration.configure(state='readonly' if selected=='endurance' and not running[0] else 'disabled')
        checkbox.configure(state='disabled' if selected in ('setup','kit','validation') or running[0] else 'normal')
    def clear(t):
        children=t.get_children()
        if children: t.delete(*children)
    def preview(*_):
        if running[0]: return
        update_mode(); clear(tree)
        if latest[0] is not None:
            latest[0]=None; clear(metrics); clear(comparisons); progress['value']=0
            for variable in variables.values(): variable.set('—')
            comparison_note.set('Aucune campagne terminée pour cette sélection.')
            status.set('Prêt pour une nouvelle campagne. Les rapports précédents restent sur disque.')
            show.configure(state='disabled'); reference_button.configure(state='disabled')
        chosen=selected_mode(); copy=(history.get() or chosen=='validation') and chosen not in ('setup','kit')
        for k in plan(chosen,copy,int(hours.get())): tree.insert('', 'end',iid=k,values=(LABELS[k],'En attente','—'))
        detail_text.set('Liste des contrôles prévus. Lance la campagne pour obtenir les résultats.')
    def detail(*_):
        selected=tree.selection(); data=latest[0] or {}
        if not selected: return
        step=next((s for s in data.get('steps',[]) if s['id']==selected[0]),None)
        if step: detail_text.set(step.get('reason') or 'Sélection terminée. Les valeurs sont disponibles dans l’onglet Mesures.')
    tree.bind('<<TreeviewSelect>>',detail)
    def start():
        if running[0]: return
        selected=selected_mode()
        if selected=='setup' and not messagebox.askyesno('Compilation','Ferme O.R.B.I.T. avant de compiler. La compilation peut télécharger les dépendances Python. Continuer ?'): return
        copy=(history.get() or selected=='validation') and selected not in ('setup','kit')
        if copy and not messagebox.askyesno('Validation privée','O.R.B.I.T. doit être complètement fermé. Une copie locale en clair de ton historique sera créée puis normalement supprimée. Un arrêt brutal peut la laisser sur le disque. Aucun contenu ne sera exporté. Continuer ?'): return
        chosen_hours=int(hours.get()); cancellation.clear(); running[0]=True; latest[0]=None; started[0]=time.monotonic(); states.clear()
        for t in (tree,metrics,comparisons): clear(t)
        for k in plan(selected,copy,chosen_hours): tree.insert('', 'end',iid=k,values=(LABELS[k],'En attente','—'))
        for key in variables: variables[key].set('0 s' if key=='elapsed' else '0')
        for widget in (launch,combo,duration,checkbox): widget.configure(state='disabled')
        stop.configure(state='normal'); progress['value']=0; status.set('Diagnostic en cours…'); show.configure(state='disabled'); tabs.select(controls)
        reference_button.configure(state='disabled'); comparison_note.set('Campagne en cours.'); detail_text.set('Les mesures seront disponibles à la fin de la campagne.')
        def task():
            try: events.put(('done',runner(root=root,mode=selected,validate_history=copy,hours=chosen_hours,cancel=cancellation,notify=lambda *v:events.put(('step',v)))))
            except Exception: events.put(('error',None))
        threading.Thread(target=task,daemon=True).start(); app.after(25,drain)
    def drain():
        # Poll only during a campaign; update elapsed once per displayed second.
        elapsed=f'{int(time.monotonic()-started[0])} s'
        if variables['elapsed'].get()!=elapsed: variables['elapsed'].set(elapsed)
        try:
            while True:
                kind,data=events.get_nowait()
                if kind=='step':
                    k,state,n,total=data; states[k]=state; tree.set(k,'status',display_state(k,state)); tree.item(k,tags=(state,)); progress['maximum']=total; progress['value']=n
                    for key,value in zip(('ok','partial','fail'),step_summary({'steps':[{'status':s} for s in states.values()]})): variables[key].set(str(value))
                else:
                    running[0]=False; launch.configure(state='normal'); combo.configure(state='readonly'); update_mode(); stop.configure(state='disabled')
                    if kind=='done':
                        tests=data.get('test_progress',{}); passed=tests.get('passed')
                        summary=(' — Tests réussis : '+str(passed)+' (repère : '+str(tests['target'])+')') if passed is not None else (' — Nombre de réussites non établi' if tests else '')
                        summary+=(' — Nettoyage temporaire incomplet' if data.get('temp_cleanup_incomplete') else '')
                        latest[0]=data
                        for s in data.get('steps',[]):
                            if tree.exists(s['id']): tree.set(s['id'],'elapsed',f"{s['elapsed_s']:.2f} s")
                            for key,value in s.get('metrics',{}).items(): metrics.insert('', 'end',values=(LABELS[s['id']],METRIC_LABELS.get(key,key),format_metric(key,value)))
                        for values in comparison_rows(data): comparisons.insert('', 'end',values=values)
                        comparison_note.set(COMPARISON_HELP.get(data.get('comparison_status'), 'Écarts mesurés ; une seule campagne ne prouve pas une régression.' if data.get('comparison') else 'Aucune référence compatible ou mode sans comparaison.'))
                        if data.get('mode') in ('complet','regression'): reference_button.configure(state='normal')
                        message=' — Rapport ODK / A_TRANSMETTRE.zip prêt.' if data.get('report_bundle_ready') else ' — Rapport principal : ODK_RAPPORT.json.'
                        status.set('Résultat : '+data['status']+summary+message); show.configure(state='normal'); detail()
                    else: status.set('Diagnostic interrompu. Vérifie le dossier et qu’aucun autre ODK ne tourne. Ne partage pas un ancien rapport.'); show.configure(state='disabled')
        except queue.Empty: pass
        if running[0]: app.after(50,drain)
    def compare_reference():
        if running[0] or latest[0] is None: return
        path=filedialog.askopenfilename(parent=app,title='Choisir un ancien rapport ODK',filetypes=[('Rapports ODK','*.json *.zip'),('JSON','*.json'),('ZIP','*.zip')])
        if not path: return
        try: rows=comparison_rows({'comparison':compare_reports(load_reference(path),latest[0])})
        except Exception:
            messagebox.showwarning('Référence refusée','Rapport illisible ou incompatible. Aucun fichier modifié.',parent=app); return
        clear(comparisons)
        for values in rows: comparisons.insert('', 'end',values=values)
        comparison_note.set('Comparaison locale indicative, non ajoutée au ZIP.' if rows else 'Aucune mesure comparable : environnement, protocole ou tests différents.')
    reference_button.configure(command=compare_reference)
    def open_report():
        data=latest[0] or {}; path=report_folder(root) if data.get('report_bundle_ready') else root/REPORT
        if path.exists() and os.name=='nt': os.startfile(str(path))
        else: messagebox.showinfo('Rapport',str(path))
    launch=ttk.Button(buttons,text='Lancer le diagnostic',style='Accent.TButton',command=start); launch.pack(side='left')
    def request_cancel():
        cancellation.set(); stop.configure(state='disabled'); status.set('Annulation demandée. La validation privée, si active, termine son nettoyage.')
    stop=ttk.Button(buttons,text='Annuler',state='disabled',command=request_cancel); stop.pack(side='left',padx=8)
    show=ttk.Button(buttons,text='Ouvrir les rapports',state='disabled',command=open_report); show.pack(side='right')
    ttk.Label(buttons,text='Rapports agrégés, sans sorties brutes.',style='Muted.TLabel').pack(side='right',padx=8)
    def close():
        if running[0]:
            if messagebox.askyesno('Diagnostic actif','Annuler le diagnostic ? La fenêtre reste ouverte jusqu’à la fin de l’annulation.'): request_cancel()
        else: app.destroy()
    app.protocol('WM_DELETE_WINDOW',close); mode.trace_add('write',preview); history.trace_add('write',preview); preview()
    if test_hook is not None: test_hook(app, {'mode':mode,'launch':launch,'stop':stop,'tree':tree,'status':status,'progress':progress,'show':show,'running':running,'combo':combo,'duration':duration,'checkbox':checkbox,'cards':variables,'metrics':metrics,'comparisons':comparisons,'tabs':tabs,'help':help_text})
    app.mainloop(); return 0
