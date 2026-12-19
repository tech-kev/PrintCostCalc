"""Gemeinsamer Hintergrund-Worker (FTP-Sync, Druckerüberwachung per MQTT).

Es läuft immer genau EIN Worker, egal wie viele Prozesse die App importieren:
Docker (gunicorn), Installer-Web-Service und printsync.service (ftp_worker.py)
versuchen alle, instance/worker.lock per flock nicht-blockierend zu sperren.
Wer die Sperre bekommt, arbeitet. Die anderen versuchen es alle 60 s erneut, damit
ein anderer Prozess übernimmt, wenn der Halter stirbt (der Kernel gibt die Sperre
beim Prozessende frei).

Der Zustand (PID, letzter Sync, MQTT-Status, letzter Fehler) liegt in der Tabelle
worker_state, weil die Weboberfläche in einem anderen Prozess laufen kann.
"""
import logging
import os
import socket
import threading
import time
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

LOCK_RETRY_SECONDS = 60
SYNC_INTERVAL_SECONDS = 300
# Nach Fehlschlägen verdoppelt sich der Abstand bis hierhin. Jeder Versuch bei hängendem
# Drucker kann dort eine Sitzung belegen, die er nie freigibt (Limit voll → nur Neustart hilft).
SYNC_BACKOFF_MAX_SECONDS = 3600
FIRST_SYNC_DELAY_SECONDS = 10
POLL_SECONDS = 2
HEARTBEAT_SECONDS = 30
STALE_AFTER_SECONDS = 150


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def lock_path_for(app):
    instance_dir = app.config.get('INSTANCE_DIR') or os.path.join(app.root_path, 'instance')
    return os.path.join(instance_dir, 'worker.lock')


def get_state(create=True):
    """WorkerState-Zeile holen (im App-Kontext)."""
    from models import WorkerState, db
    st = db.session.get(WorkerState, 1)
    if st is None and create:
        st = WorkerState(id=1, mqtt_status='aus', printer_state={})
        db.session.add(st)
        db.session.commit()
    return st


def update_state(app, **fields):
    """Felder in worker_state setzen (eigener App-Kontext, Fehler nur loggen)."""
    from models import db
    try:
        with app.app_context():
            st = get_state()
            for k, v in fields.items():
                setattr(st, k, v)
            db.session.commit()
    except Exception as e:
        logger.warning("Worker-Status konnte nicht gespeichert werden: %s", e)


def record_error(app, message):
    logger.error("Worker: %s", message)
    update_state(app, last_error=str(message)[:2000], last_error_at=utcnow())


def request_sync(app=None):
    """Manuellen FTP-Sync beim Worker anfordern (aus jedem Prozess)."""
    from models import db
    st = get_state()
    st.sync_requested_at = utcnow()
    db.session.commit()
    return st.sync_requested_at


def sync_status(since=None):
    """Stand des FTP-Syncs für die Oberfläche.

    `since`: Zeitpunkt der Anforderung (request_sync). `done` wird erst wahr, wenn ein Sync
    nach diesem Zeitpunkt begonnen und abgeschlossen hat – ein bereits laufender zählt nicht.
    """
    st = get_state()
    done = bool(since and st.sync_started_at and st.last_sync_at
                and st.sync_started_at >= since and st.last_sync_at >= st.sync_started_at)
    return {
        'done': done,
        'ok': not st.sync_failures,
        'message': st.last_sync_result or '',
        'error': st.sync_error or '',
        'failures': st.sync_failures or 0,
        'worker_alive': worker_alive(st),
    }


def worker_alive(st):
    if not st or not st.heartbeat_at:
        return False
    return (utcnow() - st.heartbeat_at).total_seconds() < STALE_AFTER_SECONDS


class BackgroundWorker:
    """Ein Thread, der die Sperre anfordert und – falls er sie hält – arbeitet."""

    def __init__(self, app, process_name='app', lock_retry=None, sync_interval=None,
                 first_sync_delay=None, poll=None, start_delay=0.0):
        from utils.locks import FileLock
        self.app = app
        self.process_name = process_name
        self.lock = FileLock(lock_path_for(app))
        self.lock_retry = lock_retry if lock_retry is not None else _env_float('PCC_WORKER_LOCK_RETRY', LOCK_RETRY_SECONDS)
        self.sync_interval = sync_interval if sync_interval is not None else _env_float('PCC_SYNC_INTERVAL', SYNC_INTERVAL_SECONDS)
        self.first_sync_delay = first_sync_delay if first_sync_delay is not None else _env_float('PCC_FIRST_SYNC_DELAY', FIRST_SYNC_DELAY_SECONDS)
        self.poll = poll if poll is not None else POLL_SECONDS
        self.start_delay = start_delay
        self._stop = threading.Event()
        self._thread = None
        self.mqtt = None
        self.is_holder = False
        self.sync_failures = 0

    # ── Lebenszyklus ────────────────────────────────────────────────────
    def start(self):
        self._thread = threading.Thread(target=self.run, daemon=True, name='pcc-worker')
        self._thread.start()
        return self._thread

    def stop(self):
        self._stop.set()

    def join(self, timeout=None):
        if self._thread:
            self._thread.join(timeout)

    def run(self):
        logged_wait = False
        if self.start_delay and self._stop.wait(self.start_delay):
            return
        while not self._stop.is_set():
            if self.lock.acquire(blocking=False):
                try:
                    self._run_as_holder()
                except Exception as e:
                    logger.exception("Worker abgestürzt: %s", e)
                    record_error(self.app, f'Worker abgestürzt: {e}')
                finally:
                    self._shutdown_services()
                    self.is_holder = False
                    self.lock.release()
                if self._stop.wait(5):
                    break
            else:
                if not logged_wait:
                    logger.info("Worker-Sperre wird von einem anderen Prozess gehalten (%s, PID %s) – "
                                "neuer Versuch alle %ss", self.process_name, os.getpid(), int(self.lock_retry))
                    logged_wait = True
                self._stop.wait(self.lock_retry)

    # ── Arbeit als Sperr-Halter ─────────────────────────────────────────
    def _run_as_holder(self):
        self.is_holder = True
        now = utcnow()
        logger.info("Worker gestartet: PID %s (%s) hält %s", os.getpid(), self.process_name, self.lock.path)
        update_state(self.app, pid=os.getpid(), hostname=socket.gethostname(),
                     process_name=self.process_name, started_at=now, heartbeat_at=now)

        next_sync = time.monotonic() + self.first_sync_delay
        update_state(self.app, next_sync_at=now + timedelta(seconds=self.first_sync_delay))
        last_heartbeat = time.monotonic()
        last_seen_request = self._read_sync_request()

        while not self._stop.is_set():
            mono = time.monotonic()
            if mono - last_heartbeat >= HEARTBEAT_SECONDS:
                update_state(self.app, heartbeat_at=utcnow(), pid=os.getpid())
                last_heartbeat = mono

            request = self._read_sync_request()
            manual = request is not None and request != last_seen_request
            if manual or mono >= next_sync:
                last_seen_request = request
                self._run_sync(manual=manual)
                next_sync = time.monotonic() + self.next_sync_delay()

            self._tick_services()
            self._stop.wait(self.poll)

    def _read_sync_request(self):
        try:
            with self.app.app_context():
                st = get_state()
                return st.sync_requested_at
        except Exception:
            return None

    def _run_sync(self, manual=False):
        from models import Settings
        from utils.ftp_sync import sync_printer_files
        with self.app.app_context():
            settings = Settings.query.first()
            enabled = bool(settings and settings.ftp_host and settings.ftp_access_code
                           and (settings.ftp_sync_enabled or manual))
        if not enabled:
            if manual:
                update_state(self.app, last_sync_at=utcnow(), last_sync_result='FTP nicht konfiguriert')
            return
        update_state(self.app, sync_started_at=utcnow())
        try:
            result = sync_printer_files(self.app)
            logger.info("FTP-Sync: %s", result)
            error = None if result.get('status') == 'ok' else result.get('message', '')
        except Exception as e:
            logger.exception("FTP-Sync fehlgeschlagen")
            error = str(e)
        if error is None:
            self.sync_failures = 0
            msg = f"{result.get('new_files', 0)} neue Dateien, {result.get('total_files', 0)} gesamt"
        else:
            self.sync_failures += 1
            minutes = round(self.next_sync_delay() / 60)
            logger.warning("FTP-Sync: %d. Fehlschlag in Folge, nächster Versuch in %d min",
                           self.sync_failures, minutes)
            msg = f"Fehler: {error} (nächster Versuch in {minutes} min)"
        now = utcnow()
        update_state(self.app, last_sync_at=now, last_sync_result=msg[:500],
                     sync_failures=self.sync_failures, sync_error=(error or '')[:2000],
                     next_sync_at=now + timedelta(seconds=self.next_sync_delay()))
        if error is not None:
            record_error(self.app, f'FTP-Sync: {error}')

    def next_sync_delay(self):
        """Abstand bis zum nächsten automatischen Sync, nach Fehlschlägen verdoppelt."""
        if not self.sync_failures:
            return self.sync_interval
        delay = self.sync_interval * 2 ** min(self.sync_failures, 16)
        return min(delay, max(self.sync_interval, SYNC_BACKOFF_MAX_SECONDS))

    # ── Druckerüberwachung (MQTT) ───────────────────────────────────────
    def _tick_services(self):
        try:
            if self.mqtt is None:
                from utils.bambu_mqtt import MqttService
                self.mqtt = MqttService(self.app)
            self.mqtt.tick()
        except Exception as e:
            logger.exception("Druckerüberwachung: %s", e)
            record_error(self.app, f'Druckerüberwachung: {e}')

    def _shutdown_services(self):
        if self.mqtt is not None:
            try:
                self.mqtt.stop()
            except Exception:
                pass
            self.mqtt = None


_started = None
_started_lock = threading.Lock()


def start_worker_thread(app, process_name='app'):
    """Worker im Hintergrund starten (einmal pro Prozess)."""
    global _started
    with _started_lock:
        if _started is not None:
            return _started
        # Unter systemd (Installer) gibt es zusätzlich printsync.service. Der Web-Prozess lässt
        # diesem dann den Vortritt, damit Probleme im Worker (z. B. beim Einlesen großer Dateien)
        # nicht die Weboberfläche treffen. Fällt printsync aus, übernimmt der Web-Prozess.
        delay = 0.0
        if process_name == 'web':
            default = 20.0 if os.environ.get('INVOCATION_ID') else 0.0
            delay = _env_float('PCC_WEB_WORKER_DELAY', default)
        _started = BackgroundWorker(app, process_name=process_name, start_delay=delay)
        _started.start()
        return _started


def run_worker_forever(app, process_name='printsync'):
    """Blockierend (für ftp_worker.py / printsync.service)."""
    w = start_worker_thread(app, process_name=process_name)
    try:
        while w._thread.is_alive():
            w.join(3600)
    except KeyboardInterrupt:
        w.stop()


def lock_holders(path):
    """PIDs, die laut /proc/locks eine flock-Sperre auf `path` halten (nur Linux, Diagnose)."""
    try:
        st = os.stat(path)
    except OSError:
        return []
    holders = []
    try:
        with open('/proc/locks') as f:
            for line in f:
                parts = line.split()
                # 1: FLOCK  ADVISORY  WRITE 1234 fd:01:5678 0 EOF
                if len(parts) < 6 or parts[1] != 'FLOCK' or '->' in parts:
                    continue
                dev_ino = parts[5].split(':')
                # Nur die Inode vergleichen: bei overlayfs weicht die Geräte-ID in
                # /proc/locks von os.stat() ab.
                if len(dev_ino) == 3 and int(dev_ino[2]) == st.st_ino:
                    holders.append(int(parts[4]))
    except OSError:
        return []
    return holders


if __name__ == '__main__':
    # Diagnose: python -m utils.worker status
    import json
    import sys
    os.environ.setdefault('PCC_WORKER_MODE', 'off')
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from app import app as _app
    with _app.app_context():
        st = get_state(create=False)
        out = {
            'lock_file': lock_path_for(_app),
            'lock_holders': lock_holders(lock_path_for(_app)),
            'pid': st.pid if st else None,
            'process_name': st.process_name if st else None,
            'heartbeat_at': st.heartbeat_at.isoformat() if st and st.heartbeat_at else None,
            'alive': worker_alive(st),
            'mqtt_status': st.mqtt_status if st else None,
        }
    print(json.dumps(out))
