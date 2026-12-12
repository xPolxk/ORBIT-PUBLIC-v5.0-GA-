"""UI component, extracted without changing behavior."""
from datetime import datetime
from orbit.ui import polling, responsiveness
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QTreeWidget, QTreeWidgetItem, QAbstractItemView)
from orbit.collectors import sources, details, process_tree


class ProcessViewMixin:
    def build_process_page(self):
        page=QWidget()
        layout=QVBoxLayout(page)
        heading=QLabel('Processus Windows — instantané')
        heading.setStyleSheet('font-size: 19pt; font-weight: 700;')
        layout.addWidget(heading)
        note=QLabel('Liste actuelle, y compris les processus d’arrière-plan. Importance : indicateur de criticité Windows si accessible, sinon nom présumé ; ce n’est ni un diagnostic de sécurité ni un conseil d’arrêt. Les exclusions par nom d’exécutable s’appliquent à cet instantané. Âge calculé depuis l’horodatage de création déclaré par Windows, pas durée d’usage. CPU et E/S cumulés depuis la création du processus (pas des taux ni du trafic disque seul), jusqu’à 256 lectures ; — = indisponible. Aucun processus n’est arrêté ou enregistré dans l’historique.')
        note.setWordWrap(True)
        layout.addWidget(note)
        bar=QHBoxLayout()
        self.process_search=QLineEdit()
        self.process_search.setPlaceholderText('Filtrer par nom, PID ou importance…')
        self.process_search.textChanged.connect(self.render_processes)
        bar.addWidget(self.process_search,1)
        refresh=QPushButton('Actualiser les processus')
        refresh.clicked.connect(self.refresh_processes)
        bar.addWidget(refresh)
        self.process_hierarchy=QPushButton("Arborescence indicative")
        self.process_hierarchy.setCheckable(True)
        self.process_hierarchy.toggled.connect(self.render_processes)
        bar.addWidget(self.process_hierarchy)
        layout.addLayout(bar)
        self.process_tree=QTreeWidget()
        self.process_tree.setColumnCount(9)
        self.process_tree.setHeaderLabels(['PROCESSUS','PID','RAM (Mio)','SESSION','IMPORTANCE INDICATIVE','CPU CUMULÉ (s)','E/S LUES (Mio)','E/S ÉCRITES (Mio)','ÂGE PROCESSUS (s)'])
        self.process_tree.setRootIsDecorated(False)
        self.process_tree.setAlternatingRowColors(True)
        self.process_tree.setUniformRowHeights(True)
        self.process_tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        for i,width in enumerate((230,80,105,110,260,125,125,125,125)):
            self.process_tree.setColumnWidth(i,width)
        layout.addWidget(self.process_tree,1)
        self.process_status=QLabel('Actualiser pour lire les processus locaux.')
        self.process_status.setWordWrap(True)
        layout.addWidget(self.process_status)
        self._process_rows=[]
        self._process_stamp=None
        return page

    @responsiveness.timed("processus")
    def render_processes(self, *_):
        with responsiveness.batch_tree(self.process_tree):
            self._populate_processes()

    def _populate_processes(self):
        term=self.process_search.text().casefold().strip()
        self.process_tree.clear()
        count=0
        tree=self.process_hierarchy.isChecked()
        self.process_tree.setRootIsDecorated(tree)
        visible=[p for p in self._process_rows if not term or term in f'{p.name} {p.pid} {p.importance}'.casefold()]
        ordered=process_tree.ordered_forest(visible) if tree else [(p,None) for p in visible]
        items={}
        for process,parent in ordered:
            memory='—' if process.memory_kib is None else f'{process.memory_kib/1024:.1f}'
            session='—' if process.session_id is None else '0 · non interactive' if process.session_id==0 else str(process.session_id)
            cpu='—' if process.cpu_seconds is None else f'{process.cpu_seconds:.1f}'
            reads='—' if process.read_bytes is None else f'{process.read_bytes/1048576:.1f}'
            writes='—' if process.write_bytes is None else f'{process.write_bytes/1048576:.1f}'
            age='—' if process.age_seconds is None else f'{process.age_seconds:.0f}'
            item=QTreeWidgetItem([process.name,str(process.pid),memory,session,process.importance,cpu,reads,writes,age])
            if parent in items: items[parent].addChild(item)
            else: self.process_tree.addTopLevelItem(item)
            items[process.pid]=item
            count+=1
        if tree: self.process_tree.expandToDepth(1)
        if self._process_stamp is not None:
            mode='Parentés indicatives, PID réutilisables ; racine si lien inconnu.' if tree else 'Tri RAM décroissante.'
            self.process_status.setText(f'{count} / {len(self._process_rows)} processus · instantané à {self._process_stamp} · {mode}')

    def refresh_processes(self, *_):
        reader=getattr(self,'_process_reader',None)
        if reader is None or self._quitting or self._collection_paused or getattr(self,'_modal_barrier',False):
            self.process_status.setText('Instantané indisponible : collecte suspendue ou moteur fermé.')
            return
        if reader.busy:
            self.process_status.setText('Lecture des processus déjà en cours…')
            return
        rules=sources.EXCLUSIONS
        try:
            accepted = reader.submit('instantané processus',lambda:details.process_snapshot(rules))
        except Exception:
            self.process_status.setText('Lecteur indisponible ; réessayez avec Actualiser.')
            return
        if accepted:
            self._process_request=rules
            polling.set_active(self,True)
            self.process_status.setText('Lecture locale des processus…')

    def invalidate_process_snapshot(self):
        # Do not expose a late result prepared before an exclusion or pause.
        self._process_request=None
        self._process_rows=[]
        self._process_stamp=None
        self.process_tree.clear()
        self.process_status.setText('Instantané annulé ; actualiser pour relire les processus.')

    def poll_process_snapshot(self):
        reader=self._process_reader
        if reader is None:
            return
        result=reader.poll()
        if result is None:
            return
        rules=self._process_request
        self._process_request=None
        if (rules is None or rules!=sources.EXCLUSIONS or self._quitting or self._collection_paused):
            return
        if result.error is not None:
            self.process_status.setText('Instantané impossible ; la liste précédente, si présente, n’est pas à jour.')
            return
        self._process_rows=result.value
        self._process_stamp=datetime.now().strftime('%H:%M:%S')
        self.render_processes()
