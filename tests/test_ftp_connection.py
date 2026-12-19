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
