"""Orchestration synchrone de la collecte, sans dépendance Qt.

Les dépendances sont injectées. Aucun thread, timer ni connexion persistante
n'est créé ici. Le consentement et les notifications restent dans l'interface.
"""
from dataclasses import dataclass
from enum import Enum, auto

MAX_LIVE_FAILURES = 5
UNAVAILABLE_SECONDS = 60


class Command(Enum):
    START = auto()
    STOP = auto()
    USER_STOP = auto()
    INTERRUPT = auto()
    CLEAR_USAGE = auto()


@dataclass(frozen=True)
class TickResult:
    added: int = 0
    state_changed: bool = False
    stopped: bool = False
    message: str = ''


class Collector:
    def __init__(self, *, db_path, foreground_fn, session_factory, usage,
                 scan_fn, full_scan_fn, clock, logger, duration_allowed_fn=lambda:True, session_allowed_fn=lambda:True):
        self.db_path = db_path
        self.foreground_fn = foreground_fn
        self.session_factory = session_factory
        self.usage = usage
        self.scan_fn = scan_fn
        self.full_scan_fn = full_scan_fn
        self.clock = clock
        self.duration_allowed_fn = duration_allowed_fn
        self.session_allowed_fn = session_allowed_fn
        self.session_blocked = False
        self.logger = logger
        self.enabled = False
        self.session = session_factory()
        self.error = False
        self.failures = 0
        self.unavailable_since = None
        self.unavailable = False

    def _stop(self):
        self.enabled = False
        self.session = self.session_factory()
        self.usage.interrupt()

    def handle(self, command):
        if command is Command.START:
            self.error = False
            self.failures = 0
            self.unavailable_since = None
            self.unavailable = False
            self.enabled = True
            self.session_blocked = False
            self.session = self.session_factory()
            self.usage.interrupt()
            self.usage.new_session()
        elif command in (Command.STOP, Command.USER_STOP):
            if command is Command.USER_STOP:
                self.error = False
            self._stop()
        elif command is Command.INTERRUPT:
            self.usage.interrupt()
        elif command is Command.CLEAR_USAGE:
            self.usage.clear()
            self.usage.new_session()
            self.session = self.session_factory()
        else:
            raise ValueError(f'Commande de collecte inconnue : {command!r}')

    def scan_one(self, fn):
        return self.scan_fn(fn, self.db_path())

    def scan_all(self):
        return self.full_scan_fn(self.db_path())

    def tick(self, now=None):
        if not self.enabled:
            return TickResult()
        unavailable = []
        try:
            allowed = self.session_allowed_fn() is True
            observation = self.foreground_fn(on_unavailable=lambda: unavailable.append(True)) if allowed else None
            # A bounded COM read may have crossed a lock/disconnect transition.
            allowed = allowed and self.session_allowed_fn() is True
            if not allowed:
                changed = not self.session_blocked
                if changed:
                    self.session = self.session_factory()
                self.session_blocked = True
                self.usage.interrupt()
                self.usage.flush_due()
                return TickResult(state_changed=changed, message='Session Windows non observable : journal suspendu.' if changed else '')
            resumed = self.session_blocked
            self.session_blocked = False
            added = self.session.poll(self.db_path(), observation)
            self.usage.sample(observation if self.duration_allowed_fn() else None)
            self.usage.flush_due()
        except Exception:
            self.logger.exception('Échec observation en direct')
            self.usage.interrupt()
            self.failures += 1
            self.error = True
            if self.failures >= MAX_LIVE_FAILURES:
                self._stop()
                return TickResult(state_changed=True, stopped=True,
                    message='Journal arrêté après 5 erreurs consécutives. Voir Diagnostics / activity.log.')
            return TickResult(state_changed=True,
                message=f'Erreur temporaire du journal ({self.failures}/{MAX_LIVE_FAILURES}), nouvelle tentative au prochain cycle.')

        self.failures = 0
        previous_unavailable = self.unavailable
        if unavailable:
            now = self.clock() if now is None else now
            if self.unavailable_since is None:
                self.unavailable_since = now
            if now - self.unavailable_since >= UNAVAILABLE_SECONDS:
                self.unavailable = True
        else:
            self.unavailable_since = None
            self.unavailable = False
        changed = previous_unavailable != self.unavailable or resumed
        message = 'Session Windows observable : reprise du journal.' if resumed else ''
        if changed:
            if self.unavailable:
                self.logger.warning('Observation indisponible depuis au moins 60 secondes.')
                message = 'Observation indisponible : vérifiez Windows et Diagnostics.'
            else:
                self.logger.info('Observation Windows rétablie (ou observation inconnue normale).')
        if self.error:
            self.error = False
            changed = True
            message = 'Journal en direct rétabli.'
        return TickResult(added=added, state_changed=changed, message=message)
