"""Three independent local analytics views. No additional Qt dependencies."""
from datetime import date, datetime
from pathlib import Path
from collections import Counter
from PySide6.QtCore import Qt, QDate, QRectF
from PySide6.QtGui import QColor, QPainter, QPen, QTextCharFormat
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QDateEdit, QComboBox, QTreeWidget, QTreeWidgetItem, QHeaderView, QCalendarWidget)
from orbit.core import analytics, storage, explorer
from orbit.collectors import sources
from orbit.ui import theme, responsiveness, annex

COLORS = ['#9b87f5','#52b7a3','#63a6e8','#e3b46b','#db87b6','#86b875','#a2aab9','#cc9277']


class ActivityGraph(QWidget):
    """Hourly bars or a foreground timeline; all values are supplied by the database."""
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(190)
        self.mode = 'hours'
        self.hours = [0]*24
        self.spans = []
        self.bounds = (0,1)
        self.range_selected=None; self._drag=None

    def set_hours(self, hours):
        self._drag=None
        self.mode, self.hours = 'hours', hours
        self.setMinimumHeight(190)
        self.update()

    def set_screen(self, bins):
        self._drag=None
        self.mode, self.screen_bins = 'screen', bins
        self.setMinimumHeight(190)
        self.update()

    def set_spans(self, start, end, rows):
        self._drag=None
        self.mode, self.bounds, self.spans = 'timeline', (start,end), rows
        self.setMinimumHeight(190)
        self.update()

    def set_tracks(self, tracks):
        self._drag=None
        self.mode, self.tracks = 'tracks', tracks
        self.setMinimumHeight(max(190,44+len(tracks['groups'])*20))
        self.setToolTip('Glisser horizontalement sur les pistes pour ouvrir la plage horaire dans Historique.')
        self.update()

    def mousePressEvent(self,event):
        if self.mode=='tracks' and self.range_selected is not None and event.button()==Qt.MouseButton.LeftButton:
            x=event.position().x()
            if 145<=x<=self.width()-14:
                self._drag=(x,x,self.width(),self.tracks['start'],self.tracks['end']); self.update(); event.accept(); return
        super().mousePressEvent(event)

    def mouseMoveEvent(self,event):
        if self._drag is not None:
            x,_,w,start,end=self._drag; self._drag=(x,event.position().x(),w,start,end); self.update(); event.accept(); return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self,event):
        if self._drag is not None:
            x,_,w,start,end=self._drag; self._drag=None; self.update(); event.accept()
            if w==self.width() and self.mode=='tracks':
                span=annex.graph_range(x,event.position().x(),w,start,end)
                if span: self.range_selected(*span)
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing)
            w,h = self.width(),self.height()
            colors=theme.current()
            p.fillRect(self.rect(), QColor(colors['graph']))
            left = 145 if self.mode == 'tracks' else 120 if self.mode == 'timeline' else 36
            width = max(1,w-left-14)
            top,bottom = 12,h-28
            p.setPen(QColor(colors['section']))
            if self.mode == 'hours':
                maximum=max(1,*self.hours)
                for i,n in enumerate(self.hours):
                    bw=width/24
                    bh=(bottom-top)*n/maximum
                    p.fillRect(QRectF(left+i*bw+2,bottom-bh,max(1,bw-4),bh),QColor(colors['bar']))
                for i in range(0,24,4):
                    p.drawText(int(left+i*width/24),h-9,f'{i:02d}h')
                p.drawText(4,top+12,str(maximum))
                if not any(self.hours):
                    p.drawText(left,top+22,'Aucune trace datée ce jour.')
            elif self.mode == 'screen':
                values=self.screen_bins
                maximum=max([60,*(v for _,v in values)])
                count=max(1,len(values)); bw=width/count
                for i,(label,n) in enumerate(values):
                    bh=(bottom-top)*n/maximum
                    p.fillRect(QRectF(left+i*bw,bottom-bh,max(.5,bw-2),bh),QColor(colors['bar']))
                    if i%max(1,(count+7)//8)==0: p.drawText(int(left+i*bw),h-9,label)
                p.drawText(4,top+12, f'{maximum/3600:.1f}h' if maximum>=3600 else f'{maximum/60:.0f}m')
                if not any(v for _,v in values): p.drawText(left,top+22,'Aucune durée mesurée sur cette période.')
            elif self.mode == 'tracks':
                tracks=self.tracks; groups=tracks['groups']; count=tracks['bins']; bw=width/count
                lane=max(1,(bottom-top)/max(1,len(groups)))
                for i,(sid,values) in enumerate(groups):
                    y=top+i*lane
                    p.setPen(QColor(colors['text']))
                    p.drawText(QRectF(5,y,left-9,lane),Qt.AlignVCenter,p.fontMetrics().elidedText(explorer.LABELS[sid],Qt.ElideRight,left-9))
                    p.setPen(QColor(colors['grid'])); p.drawLine(left,int(y+lane),left+int(width),int(y+lane))
                    peak=max(1,*values)
                    for j,n in enumerate(values):
                        if not n: continue
                        c=QColor(theme.legible(COLORS[i%len(COLORS)],colors['graph'],3)); c.setAlphaF(.3+.7*n/peak)
                        p.fillRect(QRectF(left+j*bw+1,y+3,max(1,bw-2),max(2,lane-6)),c)
                for i in range(5):
                    instant=tracks['start']+(tracks['end']-tracks['start'])*i/4
                    p.setPen(QColor(colors['section']))
                    p.drawText(int(left+i*width/4)-12,h-9,datetime.fromtimestamp(instant).strftime('%H:%M'))
                if not groups: p.drawText(left,top+22,'Aucune trace datée dans cette plage.')
            else:
                start,end=self.bounds
                duration=max(1,end-start)
                totals=Counter()
                for name,a,b in self.spans:
                    totals[name]+=b-a
                names=[name for name,_ in totals.most_common(8)]
                lane=max(14,(bottom-top)/max(1,len(names)))
                for i in range(5):
                    x=left+width*i/4
                    p.setPen(QColor(colors['grid']))
                    p.drawLine(int(x),top,int(x),bottom)
                    p.setPen(QColor(colors['section']))
                    label=datetime.fromtimestamp(start+duration*i/4).strftime('%H:%M')
                    p.drawText(int(x)-12,h-9,label)
                for i,name in enumerate(names):
                    y=top+i*lane
                    p.setPen(QColor(colors['text']))
                    p.drawText(QRectF(5,y,110,lane),Qt.AlignVCenter, p.fontMetrics().elidedText(name,Qt.ElideRight,110))
                ranks={name:i for i,name in enumerate(names)}
                lane_colors=[QColor(theme.legible(color,colors['graph'],3)) for color in COLORS[:len(names)]]
                for name,a,b in self.spans:
                    if name not in ranks: continue
                    i=ranks[name]
                    x=left+(a-start)/duration*width
                    bw=max(1,(b-a)/duration*width)
                    p.fillRect(QRectF(x,top+i*lane+3,min(bw,left+width-x),max(3,lane-6)),lane_colors[i])
                if not names:
                    p.drawText(left,top+22,'Aucun intervalle mesuré ce jour.')
            if getattr(self,'_drag',None) is not None and self.mode=='tracks':
                a,b=sorted(self._drag[:2]); a=max(left,min(left+width,a)); b=max(left,min(left+width,b)); color=QColor(colors['accent']); color.setAlphaF(.24)
                p.fillRect(QRectF(a,top,b-a,bottom-top),color)
        finally:
            p.end()


class AnalyticsPage(QWidget):
    def __init__(self, mode, open_history, request_analysis):
        super().__init__()
        self.mode=mode
        self.open_history=open_history
        self.request_analysis=request_analysis
        self.marked=[]
        layout=QVBoxLayout(self)
        layout.setContentsMargins(16,12,16,10)
        layout.setSpacing(8)
        title=QLabel({'stats':'Statistiques d’utilisation','timeline':'Chronologie des activités','calendar':'Calendrier d’activité'}[mode])
        title.setStyleSheet('font-size:19pt; font-weight:700;')
        layout.addWidget(title)
        self.info=QLabel('Données locales · durées indicatives au premier plan, pas temps de présence active.')
        self.info.setObjectName('Subtle'); self.info.setWordWrap(True); layout.addWidget(self.info)
        controls=QHBoxLayout()
        self.stat_view=QComboBox(); self.stat_view.addItems(['Activité','Temps d’écran'])
        if mode=='stats': controls.addWidget(self.stat_view)

        previous=QPushButton('‹ Jour'); previous.clicked.connect(lambda: self.shift(-1)); controls.addWidget(previous)
        self.day=QDateEdit(QDate.currentDate()); self.day.setCalendarPopup(True); self.day.setDisplayFormat('dd/MM/yyyy')
        self.day.setDateRange(QDate(1970,1,1),QDate.currentDate()); controls.addWidget(self.day)
        following=QPushButton('Jour ›'); following.clicked.connect(lambda: self.shift(1)); controls.addWidget(following)
        self.period=QComboBox(); self.period.addItems(['Jour','7 jours','30 jours','365 jours'])
        if mode=='stats': controls.addWidget(self.period)
        self.zoom=QComboBox(); self.zoom.addItems(['Journée entière','00 h – 06 h','06 h – 12 h','12 h – 18 h','18 h – 24 h'])
        self.timeline_view=QComboBox(); self.timeline_view.addItems(['Durées mesurées','Traces par source'])
        if mode=='timeline':
            controls.addWidget(self.zoom); controls.addWidget(self.timeline_view)
        controls.addStretch()
        refresh=QPushButton('↻ Actualiser'); refresh.clicked.connect(self.refresh); controls.addWidget(refresh)
        jump=QPushButton('Voir l’historique du jour'); jump.clicked.connect(self.jump); controls.addWidget(jump)
        layout.addLayout(controls)
        self.metrics=QLabel(''); self.metrics.setObjectName('AnalyticsMetric'); self.metrics.setWordWrap(True); layout.addWidget(self.metrics)
        if mode=='calendar':
            self.calendar=QCalendarWidget(); self.calendar.setMinimumDate(QDate(1970,1,1)); self.calendar.setMaximumDate(QDate.currentDate())
            layout.addWidget(self.calendar,1)
            self.calendar.selectionChanged.connect(self.calendar_selected)
            self.calendar.currentPageChanged.connect(self.refresh)
        self.graph=ActivityGraph(); layout.addWidget(self.graph)
        self.table=QTreeWidget(); self.table.setRootIsDecorated(False); self.table.setAlternatingRowColors(True)
        headers=['Logiciel','Durée mesurée','Part'] if mode=='stats' else ['Logiciel','Début observé','Fin observée','Durée'] if mode=='timeline' else ['Catégorie','Traces datées']
        self.table.setColumnCount(len(headers)); self.table.setHeaderLabels(headers)
        self.table.header().setSectionResizeMode(QHeaderView.Interactive); self.table.header().setStretchLastSection(True)
        self.table.setColumnWidth(0,245)
        if mode!='calendar': layout.addWidget(self.table,1)
        else: layout.addWidget(self.table)
        self.day.dateChanged.connect(self.day_changed)
        self.period.currentTextChanged.connect(self.refresh)
        self.zoom.currentIndexChanged.connect(self.refresh)
        self.timeline_view.currentIndexChanged.connect(self.refresh)
        self.stat_view.currentTextChanged.connect(self.refresh)

    def shift(self, amount):
        self.day.setDate(self.day.date().addDays(amount))

    def jump(self):
        self.open_history(self.day.date())

    def day_changed(self,*_):
        if self.mode=='calendar':
            self.calendar.blockSignals(True)
            self.calendar.setSelectedDate(self.day.date())
            self.calendar.setCurrentPage(self.day.date().year(), self.day.date().month())
            self.calendar.blockSignals(False)
        self.refresh()

    def calendar_selected(self):
        self.day.setDate(self.calendar.selectedDate())

    def current_request(self):
        day=self.day.date().toPython()
        if not isinstance(day,date): return None  # Qt simulé uniquement
        return analytics.ViewRequest(Path(storage.DB_PATH),self.mode,day,
            self.period.currentText() if self.mode=='stats' else 'Jour',
            self.zoom.currentIndex() if self.mode=='timeline' else 0,
            (self.calendar.yearShown(),self.calendar.monthShown()) if self.mode=='calendar' else None,
            self.mode=='stats' and self.stat_view.currentText()=='Temps d’écran',
            self.mode=='timeline' and self.timeline_view.currentText()=='Traces par source')

    def paint_calendar(self,counts):
        for q in self.marked: self.calendar.setDateTextFormat(q,QTextCharFormat())
        self.marked=[]
        peak=max([1, *counts.values()])
        for day,count in counts.items():
            if not day: continue
            q=QDate.fromString(day,'yyyy-MM-dd')
            shade=['#39304f','#52406e','#7156a0','#987bd9'][min(3,int(count/peak*4))]
            fmt=QTextCharFormat(); fmt.setBackground(QColor(shade)); fmt.setForeground(QColor(theme.foreground(shade)))
            fmt.setToolTip(f'{count} trace(s) datée(s)')
            self.calendar.setDateTextFormat(q,fmt); self.marked.append(q)

    def clear_analysis(self,message):
        self.metrics.setText(message)
        self.table.clear()
        self.graph.set_hours([0]*24)
        self.info.setText('Données locales · durées indicatives au premier plan.')
        if self.mode=='calendar': self.paint_calendar({})
        if self.mode=='stats' and self.stat_view.currentText()=='Temps d’écran': self.graph.set_screen([])

    def refresh(self,*_):
        try:
            req=self.current_request()
            if req is not None and self.request_analysis(req):
                self.clear_analysis('Analyse en cours…')
        except Exception as exc:
            self.analysis_failed(exc)

    def analysis_failed(self,exc):
        sources.logger.warning('Analyse indisponible (%s).',type(exc).__name__)
        self.clear_analysis('Analyse indisponible. Réessayez avec Actualiser.')

    def present_analysis(self,data):
        with responsiveness.batch_tree(self.table):
            self._populate_analysis(data)

    def _populate_analysis(self,data):
        try:
            result=data['summary']
            self.metrics.setText(f"{result['traces']} traces datées  ·  {analytics.duration(result['seconds'])} au premier plan  ·  {len(result['apps'])} logiciels mesurés")
            self.table.clear()
            items=[]
            if self.mode=='stats' and 'screen' in data:
                screen=data['screen']; previous=data['previous_screen']; total=screen['seconds']; days=screen['observed_days']
                avg=analytics.duration(screen['mean']) if screen['mean'] is not None else '—'
                self.metrics.setText(f"{analytics.duration(total)} mesurées  ·  Moyenne / jour observé : {avg}  ·  {days}/{screen['calendar_days']} jours avec mesures")
                self.info.setText(f"Temps au premier plan, pas présence certaine. Période précédente : {analytics.duration(previous['seconds'])} mesurées. Sans mesure (période calendaire entière) : {analytics.duration(screen['unmeasured_seconds'])}. Les interruptions et jours sans mesure sont inconnus, pas de l’inactivité confirmée.")
                self.table.setColumnCount(5); self.table.setHeaderLabels(['Logiciel','Temps total','Moy. / jour observé','Séquences mesurées','Part'])
                for col,width in enumerate((245,145,155,140)): self.table.setColumnWidth(col,width)
                self.graph.set_screen(screen['bins'])
                for name,seconds,sessions in screen['apps'][:1000]:
                    pretty={'chrome.exe':'Google Chrome','explorer.exe':'Explorateur Windows','vlc.exe':'VLC','steam.exe':'Steam','snippingtool.exe':'Outil Capture d’écran','photos.exe':'Photos','mspaint.exe':'Paint'}.get(name.casefold(),name)
                    items.append(QTreeWidgetItem([pretty,analytics.duration(seconds),analytics.duration(seconds/days) if days else '—',str(sessions),f'{100*seconds/total if total else 0:.1f} %']))
                if screen['ambiguous_seconds']:
                    secs=screen['ambiguous_seconds']; items.append(QTreeWidgetItem(['Chevauchements non attribués',analytics.duration(secs),analytics.duration(secs/days) if days else '—','—',f'{100*secs/total:.1f} %']))
            elif self.mode=='stats':
                self.table.setColumnCount(3); self.table.setHeaderLabels(['Logiciel','Durée mesurée','Part']); self.table.setColumnWidth(1,145)
                self.graph.set_hours(data['hours'])
                for name,seconds in result['apps'][:1000]:
                    share=100*seconds/result['seconds'] if result['seconds'] else 0
                    items.append(QTreeWidgetItem([name,analytics.duration(seconds),f'{share:.1f} %']))
                ambiguous=max(0,result['seconds']-sum(seconds for _,seconds in result['apps']))
                if ambiguous>1e-6:
                    items.append(QTreeWidgetItem(['Chevauchements non attribués',analytics.duration(ambiguous),f'{100*ambiguous/result["seconds"]:.1f} %']))
                last, previous=data['previous']
                self.info.setText(f"Période précédente (fin {last:%d/%m/%Y}) : {previous['traces']} traces, {analytics.duration(previous['seconds'])} au premier plan. Graphique du jour sélectionné ; durées indicatives.")
            elif self.mode=='timeline' and 'tracks' in data:
                tracks=data['tracks']; self.graph.set_tracks(tracks)
                self.metrics.setText(f"{tracks['records']} traces datées dans la plage · {len(tracks['groups'])} sources")
                self.table.setColumnCount(5); self.table.setHeaderLabels(['Date locale','Source','Preuve','Nature de date','ID trace'])
                for rid,stamp,sid,proof,kind in tracks['details']:
                    items.append(QTreeWidgetItem([datetime.fromtimestamp(stamp).astimezone().strftime('%H:%M:%S %z'),explorer.LABELS[sid],proof,kind,str(rid)]))
                self.info.setText('Intensité relative par source ; une case vide ne prouve pas l’inactivité. O : observé, D : déclaré, I : indice, N : inconnu.'+(' 200 dernières traces affichées.' if tracks['limited'] else ''))
            elif self.mode=='timeline':
                self.table.setColumnCount(4); self.table.setHeaderLabels(['Logiciel','Début observé','Fin observée','Durée'])
                a,b,rows,truncated=data['timeline']
                self.graph.set_spans(a,b,rows)
                for name,s,e in rows:
                    items.append(QTreeWidgetItem([name,datetime.fromtimestamp(s).strftime('%H:%M:%S'),datetime.fromtimestamp(e).strftime('%H:%M:%S'),analytics.duration(e-s)]))
                self.info.setText('Intervalles mesurés uniquement. Plage sélectionnée : graphique des 8 logiciels principaux ; liste de 5 000 intervalles maximum.'+(' Liste tronquée.' if truncated else ''))
            else:
                self.graph.set_hours(data['hours'])
                self.paint_calendar(data['calendar'])
                for name,count in result['categories']:
                    items.append(QTreeWidgetItem([name or 'Non classé',str(count)]))
                self.info.setText('Intensité relative des traces datées du mois affiché. Les références sans date restent dans les archives.')
            self.table.addTopLevelItems(items)
        except Exception as exc:
            self.analysis_failed(exc)
