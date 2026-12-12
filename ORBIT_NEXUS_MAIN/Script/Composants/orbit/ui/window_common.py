"""Shared window contracts, labels and action guards."""
import os
import ntpath
from functools import wraps
from orbit import __version__
from orbit.core import history
from orbit.core import chrome_sync
from PySide6.QtWidgets import QMessageBox
from orbit.collectors import sources
from orbit.collectors import live
from orbit.collectors import details

APP_NAME = "O.R.B.I.T."
APP_VERSION = __version__

NAV_ITEMS = [
    ("Historique", "Tout"),
    ("Fichiers", "files"),
    ("Explorateur Windows", "folders"),
    ("Logiciels", "apps"),
    ("Internet", "web"),
    ("Jeux Steam", "games"),
    ("Médias VLC", "media"),
    ("Processus Windows", "processes"),
    ("Autres références", "references"),
    ("Archives", "archive"),
    ("Statistiques", "stats"),
    ("Chronologie", "timeline"),
    ("Calendrier", "calendar"),
]
SCOPE_LABELS = {"2 dernières heures": history.SCOPE_RECENT, "Archives (auto. et manuelles)": history.SCOPE_ARCHIVE, "Tout l’historique": history.SCOPE_ALL, **{f"{h} dernières heures": f"last_{h}h" for h in (4, 6, 12, 24)}}

NAV_CATEGORIES = {
    "files": (sources.CAT_FILE_OPENED, sources.CAT_MODIFIED, sources.CAT_REFERENCE, details.CAT_DOWNLOAD),
    "folders": (sources.CAT_FOLDER, live.FOLDER, live.FOLDER_GONE),
    "apps": (sources.CAT_APP, live.APP, live.BROWSER, live.APP_GONE, live.BROWSER_GONE),
    "web": (live.BROWSER, live.BROWSER_GONE, details.CAT_WEB, details.CAT_DOWNLOAD),
    "games": (details.CAT_GAME,),
    "media": (details.CAT_MEDIA,),
    "references": (sources.CAT_REFERENCE,),
}

_JOURS_FR = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
_MOIS_FR = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet",
            "août", "septembre", "octobre", "novembre", "décembre"]

RELIABILITY_COLORS = {sources.REL_HIGH: "high", sources.REL_MEDIUM: "medium", sources.REL_LOW: "low"}


def open_chrome_address(parent,path):
    url=details.chrome_url(path,chrome_sync.FULL)
    if not url: return False
    if QMessageBox.question(parent,'Ouvrir une adresse Chrome',
            'Ouvrir cette adresse HTTP(S) dans votre navigateur ? Cela peut transmettre les paramètres au site.',
            QMessageBox.Yes | QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
        return False
    try:
        # ShellExecute via startfile opens only the validated HTTP(S) URL.
        os.startfile(url)
        return True
    except Exception:
        QMessageBox.warning(parent,'Ouverture impossible','Le navigateur n’a pas pu être ouvert.')
        return False


def open_path(path):
    if not path:
        return
    if ntpath.splitext(path)[1].lstrip('.').upper() in sources.EXE_EXTS | {'PS1', 'VBS', 'JS', 'WSF', 'LNK', 'HTA'}:
        if QMessageBox.question(None, "Ouverture d’un fichier exécutable", f"Ouvrir ce fichier peut exécuter du code :\n{path}\n\nContinuer ?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
    try:
        os.startfile(path)
    except Exception as e:
        QMessageBox.warning(None, "Ouverture impossible", f"Impossible d'ouvrir :\n{path}\n\n{e}")


def day_label(d, today, yesterday):
    if d == today:
        return "Aujourd'hui"
    if d == yesterday:
        return "Hier"
    return f"{_JOURS_FR[d.weekday()]} {d.day} {_MOIS_FR[d.month - 1]} {d.year}"


def modal_barrier(method):
    """Prevent timers from admitting a job during modal user input/commit."""
    @wraps(method)
    def guarded(self,*args,**kwargs):
        if getattr(self,'_modal_barrier',False):
            return
        if not self.worker_idle():
            QMessageBox.information(self,'Opération en cours','Attendez la fin de l’opération de fond avant de modifier ce réglage.')
            return
        self._modal_barrier = True
        reader = None
        ready = False
        try:
            manual = getattr(self, "_manual_reader", None)
            if manual is not None:
                if manual.busy:
                    self.status.setText("Import volontaire annulé avant écriture ; relancez-le après ce réglage.")
                manual.invalidate()
            reader = getattr(self, "_analytics_reader", None)
            if reader is not None:
                reader.invalidate()
            if getattr(self, "_reference_reader", None) is not None:
                self.invalidate_reference_reads()
            ready = True
            return method(self, *args, **kwargs)
        finally:
            # Even a failed reader invalidation must release the modal barrier.
            self._modal_barrier = False
            page = getattr(self, "analytics_pages", {}).get(getattr(self, "current_view", None))
            if ready and reader is not None and page is not None and not self._quitting:
                page.refresh()
    return guarded

