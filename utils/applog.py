"""Eigene Logdateien in instance/logs/ – für die Diagnose-Schnittstelle (diag_routes.py).

Die App darf das systemd-Journal nicht lesen und Web- und Worker-Prozess sind getrennt. Deshalb schreibt
jeder Prozess zusätzlich eine eigene, rotierende Datei (web.log, printsync.log).
"""
import glob
import logging
import os
import re
import time
from logging.handlers import RotatingFileHandler

FORMAT = '%(asctime)s [%(name)s] %(levelname)s %(message)s'
MAX_BYTES = 1024 * 1024
BACKUPS = 3
LEVELS = ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')

_RECORD = re.compile(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) \[[^\]]*\] ([A-Z]+) ')


def log_dir(app):
    instance = app.config.get('INSTANCE_DIR') or os.path.join(app.root_path, 'instance')
    return os.path.join(instance, 'logs')


class _Formatter(logging.Formatter):
    """Ein Eintrag = eine Zeile mit Zeitstempel. Meldungen enthalten teils Eingaben von außen (Pfade, Namen):
    Ohne das Ersetzen von Zeilenumbrüchen ließen sich damit Einträge vortäuschen. Tracebacks werden eingerückt."""

    def format(self, record):
        record.message = record.getMessage()
        record.asctime = self.formatTime(record, self.datefmt)
        text = re.sub(r'[\x00-\x1f\x7f]', '?', self.formatMessage(record))
        # nicht record.exc_text: das teilen sich alle Handler
        extra = self.formatException(record.exc_info) if record.exc_info else ''
        if record.stack_info:
            extra += '\n' + record.stack_info
        return text + ''.join(f'\n  {line}' for line in re.split(r'[\r\n]+', extra) if line)


class _FloodFilter(logging.Filter):
    """Warnungen, die jeder ohne Anmeldung auslösen kann (Login, CSRF), begrenzen – sonst ließen sich damit
    die übrigen Einträge aus der rotierenden Datei verdrängen. Das normale Log bleibt vollständig."""
    PER_MINUTE = 10
    LOGGERS = ('app', 'utils.security')

    def __init__(self):
        super().__init__()
        self._window, self._count = 0, 0

    def filter(self, record):
        if record.levelno != logging.WARNING or record.name not in self.LOGGERS:
            return True
        window = int(time.monotonic() // 60)
        if window != self._window:
            self._window, self._count = window, 0
        self._count += 1
        return self._count <= self.PER_MINUTE


class _PrivateFileHandler(RotatingFileHandler):
    """Logdatei nur für den Dienst-Benutzer lesbar (enthält Benutzernamen und IP-Adressen)."""

    def _open(self):
        fd = os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        return os.fdopen(fd, self.mode, encoding=self.encoding, errors=self.errors)


def setup(app, process_name):
    """Logdatei für diesen Prozess einrichten. Scheitert das, läuft die App ohne sie weiter."""
    directory = log_dir(app)
    try:
        os.makedirs(directory, mode=0o750, exist_ok=True)
        handler = _PrivateFileHandler(os.path.join(directory, f'{process_name}.log'), maxBytes=MAX_BYTES,
                                      backupCount=BACKUPS, encoding='utf-8', errors='replace')
    except OSError as e:
        logging.getLogger(__name__).warning("Logdatei in %s nicht möglich: %s", directory, e)
        return None
    handler.setFormatter(_Formatter(FORMAT))
    handler.addFilter(_FloodFilter())
    logging.getLogger().addHandler(handler)
    return handler


def _records(path, process):
    """[(zeit, stufe, prozess, text)] – mehrzeilige Einträge (Tracebacks) bleiben zusammen."""
    out = []
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            for line in f:
                line = line.rstrip('\n')
                m = _RECORD.match(line)
                if m:
                    out.append([m.group(1), m.group(2), process, line])
                elif out:
                    out[-1][3] += '\n' + line
    except OSError:
        pass
    return out


def read(directory, limit=200, level=None, query='', since='', process=None):
    """Die letzten `limit` passenden Einträge aller Prozesse, älteste zuerst."""
    records = []
    for path in glob.glob(os.path.join(directory, '*.log*')):
        name = os.path.basename(path).split('.log', 1)[0]
        if process and name != process:
            continue
        records += _records(path, name)
    if level in LEVELS:
        wanted = LEVELS[LEVELS.index(level):]
        records = [r for r in records if r[1] in wanted]
    if since:
        records = [r for r in records if r[0] >= since]
    if query:
        q = query.casefold()
        records = [r for r in records if q in r[3].casefold()]
    records.sort(key=lambda r: r[0])
    return records[-limit:]
