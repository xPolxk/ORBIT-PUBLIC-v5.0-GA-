"""Opt-in Chrome history sync settings and scheduling; no Qt or source reads."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import time
from orbit.core.atomic_file import atomic_text

CONSENT_VERSION = 2

MANUAL, STARTUP, AUTOMATIC = 'manual', 'startup', 'automatic'
MODES = (MANUAL, STARTUP, AUTOMATIC)
LABELS = {MANUAL: 'Manuel', STARTUP: 'Au démarrage', AUTOMATIC: 'Automatique (journal actif)'}
INTERVAL = 3.0
FAILURE_INTERVAL = 15.0
STARTUP_PAGE_INTERVAL = 60.0
DOMAIN, PATH, FULL = 'domain', 'path', 'full'
PRECISIONS = (DOMAIN, PATH, FULL)
PRECISION_LABELS = {DOMAIN: 'Domaine uniquement', PATH: 'Adresse sans paramètres ni fragment', FULL: 'Adresse détaillée (paramètres sensibles connus filtrés)'}


def normalize_domains(text):
    if not isinstance(text, str) or len(text) > 16000:
        raise ValueError('Liste de domaines invalide.')
    result = set()
    for raw in text.splitlines():
        value = raw.strip().rstrip('.').lower()
        if not value:
            continue
        try:
            value = value.encode('idna').decode('ascii')
        except UnicodeError:
            raise ValueError('Domaine exclu invalide.') from None
        if len(value) > 253 or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', p) for p in value.split('.')):
            raise ValueError('Indiquez un domaine par ligne, sans URL, port, chemin ni joker.')
        result.add(value)
    return tuple(sorted(result))


def domain_excluded(host, domains):
    try:
        host = host.rstrip('.').lower().encode('idna').decode('ascii')
    except (AttributeError, UnicodeError):
        return True
    return any(host == d or host.endswith('.' + d) for d in domains)


def valid_profile(profile):
    return isinstance(profile, str) and bool(re.fullmatch(r'Default|Profile [0-9]{1,6}', profile))


def chrome_root():
    local = os.environ.get('LOCALAPPDATA')
    if not local or not Path(local).is_absolute():
        raise ValueError('Dossier local de l’utilisateur indisponible.')
    return Path(local) / 'Google' / 'Chrome' / 'User Data'


def selected_profile(path):
    p = Path(os.path.abspath(os.fspath(path)))
    if p.name != 'History' or not valid_profile(p.parent.name) or p.parent.parent != chrome_root():
        raise ValueError('Sélectionnez le fichier History de votre profil Chrome local (Default ou Profile N).')
    return p.parent.name


@dataclass(frozen=True)
class Settings:
    mode: str = MANUAL
    profile: str = ''
    domains: tuple = ()
    precision: str = DOMAIN
    downloads: bool = False

    def __post_init__(self):
        if type(self.downloads) is not bool or (self.downloads and self.mode == MANUAL):
            raise ValueError("Autorisation des téléchargements invalide.")
        if self.precision not in PRECISIONS:
            raise ValueError("Précision Chrome invalide.")
        if not isinstance(self.mode,str) or not isinstance(self.profile,str) or self.mode not in MODES or (self.profile and not valid_profile(self.profile)) or (self.mode != MANUAL and not valid_profile(self.profile)):
            raise ValueError('Réglages Chrome invalides ; synchronisation désactivée.')
        if not isinstance(self.domains, tuple) or not all(isinstance(d,str) for d in self.domains) or normalize_domains('\n'.join(self.domains)) != self.domains:
            raise ValueError('Exclusions Chrome invalides ; synchronisation désactivée.')

    def path(self):
        if not valid_profile(self.profile):
            raise ValueError('Aucun profil Chrome autorisé.')
        return chrome_root() / self.profile / 'History'


def load(directory):
    try:
        path = Path(directory) / 'chrome_sync.json'
        with path.open('r', encoding='utf-8') as stream:
            raw = stream.read(32001)
    except FileNotFoundError:
        return Settings()
    if len(raw) > 32000:
        raise ValueError('Réglages Chrome invalides.')
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) not in ({'mode','profile','domains'}, {'mode','profile','domains','consent_version','consent_at'}, {'mode','profile','domains','consent_version','consent_at','precision'}, {'mode','profile','domains','consent_version','consent_at','precision','downloads'}) or not isinstance(data['domains'],list):
        raise ValueError('Réglages Chrome invalides.')
    cfg=Settings(data['mode'], data['profile'], tuple(data['domains']), data.get('precision',DOMAIN), data.get('downloads',False))
    consent_at=data.get('consent_at')
    if (cfg.mode != MANUAL or cfg.precision != DOMAIN) and (data.get('consent_version') != CONSENT_VERSION or type(consent_at) not in (int,float) or not 0 < consent_at <= time.time()+300):
        return Settings(MANUAL,cfg.profile,cfg.domains)
    return cfg


def save(directory, config):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    atomic_text(directory/'chrome_sync.json', json.dumps({'mode':config.mode,'profile':config.profile,'domains':config.domains,'precision':config.precision,'downloads':config.downloads,'consent_version':CONSENT_VERSION,'consent_at':time.time()},ensure_ascii=False))


class Schedule:
    def __init__(self, config=None):
        self.reset(config or Settings())

    def reset(self, config):
        self.config = config
        self.next_at = None
        self.startup_done = False
        self.startup_failures = 0

    def due(self, now, *, live, paused=False, busy=False, closing=False):
        if paused or busy or closing or self.config.mode == MANUAL:
            return False
        if self.config.mode == STARTUP:
            return not self.startup_done and (self.next_at is None or now >= self.next_at)
        return live and (self.next_at is None or now >= self.next_at)

    def accepted(self, now):
        if self.config.mode == STARTUP:
            self.startup_done = True
        else:
            self.next_at = now + INTERVAL

    def finished(self, now):
        # Bound the successful poll cadence, including unchanged snapshots.
        if self.config.mode == AUTOMATIC:
            self.next_at = now + INTERVAL

    def more_pages(self, now):
        if self.config.mode == STARTUP:
            self.startup_done = False
            self.startup_failures = 0
            self.next_at = now + STARTUP_PAGE_INTERVAL

    def discarded(self):
        # A user pause invalidates a read before it can commit, not a source failure.
        if self.config.mode == STARTUP:
            self.startup_done = False

    def failed(self, now):
        if self.config.mode == STARTUP:
            self.startup_failures += 1
            if self.startup_failures <= 3:
                self.startup_done = False
                self.next_at = now + (60,300,900)[self.startup_failures-1]
        else:
            self.next_at = now + FAILURE_INTERVAL
