"""FTP-Verbindung zum Drucker: Ablehnung erkennen, Verbindungen immer schließen, Backoff im Worker."""
import socket
import threading

import pytest

from tests.test_reparse import FakeFTP, db_reset  # noqa: F401  (Fixture)


def _plain_server(reply):
    """Server auf localhost, der wie ein volles Bambu-FTP sofort Klartext sendet.

    Liefert (port, closed): closed wird gesetzt, sobald der Client die Verbindung schließt.
    """
    srv = socket.socket()
    srv.bind(('127.0.0.1', 0))
    srv.listen(1)
    closed = threading.Event()

    def serve():
        conn, _ = srv.accept()
        conn.settimeout(10)
        try:
            conn.sendall(reply)
            while conn.recv(4096):
                pass
            closed.set()
        except socket.timeout:
            pass
        except OSError:
            # Reset statt FIN: der Client schließt mit ungelesenen Daten im Puffer
            closed.set()
        finally:
            conn.close()
            srv.close()

    threading.Thread(target=serve, daemon=True).start()
    return srv.getsockname()[1], closed


def test_too_many_connections_is_reported_clearly_and_socket_closed():
    from utils.ftp_sync import BambuFTP, PrinterRefused
    from utils.security import describe_ftp_error
    port, closed = _plain_server(b'421 There are too many connections from your internet address.\r\n')
    with pytest.raises(PrinterRefused) as exc:
        BambuFTP().connect('127.0.0.1', port=port, timeout=5)
    assert closed.wait(5), 'Socket wurde nach dem Fehlschlag nicht geschlossen'
    assert 'Drucker neu starten' in describe_ftp_error(exc.value)


class BrokenFTP(FakeFTP):
    def __init__(self):
        super().__init__({})
        self.quit_called = False

    def quit(self):
        self.quit_called = True


def test_sync_closes_connection_on_error(db_reset, flask_app, monkeypatch):  # noqa: F811
    import utils.ftp_sync as fs
    ftp = BrokenFTP()
    monkeypatch.setattr(fs, 'connect_to_printer', lambda host, code: ftp)
    monkeypatch.setattr(fs, 'list_printer_files', lambda f: (_ for _ in ()).throw(RuntimeError('kaputt')))
    result = fs.sync_printer_files(flask_app)
    assert result['status'] == 'error'
    assert ftp.quit_called


def test_close_connection_falls_back_to_close():
    from utils.ftp_sync import close_connection

    class Dead:
        closed = False

        def quit(self):
            raise OSError('weg')

        def close(self):
            self.closed = True

    d = Dead()
    close_connection(d)
    assert d.closed


def test_worker_backs_off_after_failures_and_resets(db_reset, flask_app, monkeypatch):  # noqa: F811
    import utils.ftp_sync as fs
    from models import WorkerState, db
    from utils.worker import SYNC_BACKOFF_MAX_SECONDS, BackgroundWorker
    w = BackgroundWorker(flask_app, process_name='backoff', sync_interval=300)
    results = {'status': 'error', 'message': 'Verbindung fehlgeschlagen'}
    monkeypatch.setattr(fs, 'sync_printer_files', lambda app: dict(results))

    assert w.next_sync_delay() == 300
    delays = []
    for _ in range(5):
        w._run_sync(manual=True)
        delays.append(w.next_sync_delay())
    assert delays == [600, 1200, 2400, SYNC_BACKOFF_MAX_SECONDS, SYNC_BACKOFF_MAX_SECONDS]
    db.session.expire_all()
    assert 'nächster Versuch in 60 min' in db.session.get(WorkerState, 1).last_sync_result

    results.update(status='ok', new_files=0, total_files=3)
    w._run_sync(manual=True)
    assert w.next_sync_delay() == 300


# ── Anzeige in der Oberfläche (SOF-161) ─────────────────────────────────

def _reset_sync_state():
    from models import db
    from utils.worker import get_state
    st = get_state()
    st.sync_failures, st.sync_error, st.next_sync_at = 0, '', None
    st.sync_requested_at = st.sync_started_at = st.last_sync_at = None
    st.heartbeat_at = None
    db.session.commit()


def test_worker_stores_failure_for_display_and_clears_on_success(db_reset, flask_app, monkeypatch):  # noqa: F811
    import utils.ftp_sync as fs
    from models import WorkerState, db
    from utils.worker import BackgroundWorker, utcnow
    _reset_sync_state()
    w = BackgroundWorker(flask_app, process_name='anzeige', sync_interval=300)
    results = {'status': 'error', 'message': 'Drucker lehnt FTP-Verbindungen ab – Drucker neu starten'}
    monkeypatch.setattr(fs, 'sync_printer_files', lambda app: dict(results))

    before = utcnow()
    w._run_sync(manual=True)
    w._run_sync(manual=True)
    db.session.expire_all()
    st = db.session.get(WorkerState, 1)
    assert st.sync_failures == 2
    assert st.sync_error == results['message']
    # zwei Fehlschläge → 20 min Abstand
    assert 1190 <= (st.next_sync_at - before).total_seconds() <= 1210

    results.clear()
    results.update(status='ok', new_files=1, total_files=4)
    w._run_sync(manual=True)
    db.session.expire_all()
    st = db.session.get(WorkerState, 1)
    assert st.sync_failures == 0 and st.sync_error == ''
    assert st.last_sync_result == '1 neue Dateien, 4 gesamt'


def test_sync_status_done_only_for_sync_started_after_request(db_reset):  # noqa: F811
    from datetime import timedelta
    from models import db
    from utils.worker import get_state, request_sync, sync_status
    _reset_sync_state()
    st = get_state()
    # Ein schon laufender Sync (vor der Anforderung gestartet) zählt nicht
    st.sync_started_at = st.last_sync_at = None
    db.session.commit()
    since = request_sync()
    st.sync_started_at = since - timedelta(seconds=5)
    st.last_sync_at = since + timedelta(seconds=1)
    db.session.commit()
    assert sync_status(since)['done'] is False
    # Danach gestarteter und beendeter Sync → fertig, mit Fehler
    st.sync_started_at = since + timedelta(seconds=2)
    st.last_sync_at = since + timedelta(seconds=3)
    st.sync_failures, st.sync_error = 1, 'kaputt'
    db.session.commit()
    out = sync_status(since)
    assert out['done'] is True and out['ok'] is False and out['error'] == 'kaputt'
    # Noch nicht beendet (last_sync_at vom vorigen Lauf)
    st.sync_started_at = since + timedelta(seconds=4)
    db.session.commit()
    assert sync_status(since)['done'] is False


def _login(client):
    r = client.post('/login', data={'username': 'admin', 'password': 'test1234'})
    assert r.status_code == 302


def test_sync_api_rejects_unconfigured_and_reports_status(db_reset, client):  # noqa: F811
    from models import Settings, db
    _reset_sync_state()
    _login(client)
    r = client.post('/api/ftp/sync')
    assert r.status_code == 200
    requested = r.get_json()['requested_at']
    st = client.get('/api/ftp/sync/status?since=' + requested).get_json()
    assert st['done'] is False and st['worker_alive'] is False

    s = Settings.query.first()
    s.ftp_access_code = ''
    db.session.commit()
    r = client.post('/api/ftp/sync')
    assert r.status_code == 400 and 'nicht konfiguriert' in r.get_json()['error']


def test_failure_banner_on_printer_files_and_planner(db_reset, client):  # noqa: F811
    from datetime import timedelta
    from models import db
    from utils.worker import get_state, utcnow
    _reset_sync_state()
    _login(client)
    for url in ('/printer-files', '/plan/planner', '/plan', '/plan/jetzt'):
        assert b'data-sync-status' not in client.get(url).data, url

    st = get_state()
    st.sync_failures, st.sync_error = 3, 'Drucker lehnt FTP-Verbindungen ab – Drucker neu starten'
    st.last_sync_at, st.next_sync_at = utcnow(), utcnow() + timedelta(minutes=40)
    db.session.commit()
    for url in ('/printer-files', '/plan/planner', '/plan', '/plan/jetzt'):
        html = client.get(url).get_data(as_text=True)
        assert 'data-sync-status' in html, url
        assert 'Drucker neu starten' in html and '3× in Folge' in html, url
