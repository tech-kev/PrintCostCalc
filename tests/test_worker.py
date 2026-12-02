"""Worker-Singleton: nur ein Prozess hält die Sperre, bei Ausfall übernimmt ein anderer."""
import os
import signal
import subprocess
import sys
import textwrap
import time

from tests.conftest import ROOT

HOLDER_SCRIPT = textwrap.dedent('''
    import os, sys, time
    sys.path.insert(0, {root!r})
    from utils.locks import FileLock
    lock = FileLock(sys.argv[1])
    retry = float(sys.argv[2])
    while True:
        if lock.acquire(blocking=False):
            print('HOLDER', os.getpid(), flush=True)
            while True:
                time.sleep(0.1)
        print('WAITING', os.getpid(), flush=True)
        time.sleep(retry)
''')


def _spawn(tmp_path, lock, retry=0.3):
    script = tmp_path / 'holder.py'
    script.write_text(HOLDER_SCRIPT.format(root=ROOT))
    return subprocess.Popen([sys.executable, str(script), str(lock), str(retry)],
                            stdout=subprocess.PIPE, text=True)


def _first_line(proc, timeout=10):
    import selectors
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ)
    end = time.time() + timeout
    while time.time() < end:
        if sel.select(timeout=0.2):
            line = proc.stdout.readline()
            if line:
                return line.strip()
    raise AssertionError('keine Ausgabe vom Prozess')


def _wait_for(proc, prefix, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        line = _first_line(proc, timeout=end - time.time())
        if line.startswith(prefix):
            return line
    raise AssertionError(f'{prefix} nicht erreicht')


def test_two_processes_only_one_holds_lock_and_takeover(tmp_path):
    lock = tmp_path / 'worker.lock'
    a = _spawn(tmp_path, lock)
    try:
        assert _first_line(a).startswith('HOLDER')
        b = _spawn(tmp_path, lock)
        try:
            assert _first_line(b).startswith('WAITING')
            # weiterhin genau ein Halter
            from utils.worker import lock_holders
            assert lock_holders(str(lock)) == [a.pid]
            # Halter stirbt → b übernimmt beim nächsten Versuch
            a.send_signal(signal.SIGKILL)
            a.wait(5)
            _wait_for(b, 'HOLDER')
            assert lock_holders(str(lock)) == [b.pid]
        finally:
            b.kill()
            b.wait(5)
    finally:
        if a.poll() is None:
            a.kill()
            a.wait(5)


def test_same_process_second_worker_does_not_get_lock(flask_app, tmp_path):
    """Auch zwei Worker-Objekte im selben Prozess schließen sich gegenseitig aus."""
    from utils.worker import BackgroundWorker
    w1 = BackgroundWorker(flask_app, process_name='t1', lock_retry=0.2, first_sync_delay=3600, poll=0.1)
    w2 = BackgroundWorker(flask_app, process_name='t2', lock_retry=0.2, first_sync_delay=3600, poll=0.1)
    w1.lock.path = w2.lock.path = str(tmp_path / 'w.lock')
    w1.start()
    time.sleep(0.5)
    w2.start()
    time.sleep(0.6)
    try:
        assert w1.is_holder and not w2.is_holder
        w1.stop()
        w1.join(5)
        end = time.time() + 5
        while time.time() < end and not w2.is_holder:
            time.sleep(0.1)
        assert w2.is_holder
    finally:
        w1.stop()
        w2.stop()
        w2.join(5)


def test_worker_records_state_in_db(flask_app, tmp_path):
    from models import WorkerState, db
    from utils.worker import BackgroundWorker
    w = BackgroundWorker(flask_app, process_name='dbtest', lock_retry=0.2, first_sync_delay=3600, poll=0.1)
    w.lock.path = str(tmp_path / 'w2.lock')
    w.start()
    try:
        end = time.time() + 5
        while time.time() < end:
            with flask_app.app_context():
                st = db.session.get(WorkerState, 1)
                if st and st.process_name == 'dbtest':
                    assert st.pid == os.getpid()
                    break
            time.sleep(0.1)
        else:
            raise AssertionError('Worker-Status nicht in der DB')
    finally:
        w.stop()
        w.join(5)


def test_ftp_worker_import_does_not_start_second_worker(tmp_path):
    """ftp_worker.py darf durch `import app` keinen zusätzlichen Worker starten."""
    env = dict(os.environ)
    env.pop('PCC_WORKER_MODE', None)
    env['PCC_INSTANCE_DIR'] = str(tmp_path / 'inst')
    env['DATABASE_URL'] = 'sqlite:///' + str(tmp_path / 'inst' / 'db.sqlite')
    code = textwrap.dedent('''
        import os, sys, threading
        sys.argv = ['ftp_worker.py']
        import ftp_worker
        names = [t.name for t in threading.enumerate()]
        print('WORKERS', names.count('pcc-worker'), os.environ.get('PCC_WORKER_MODE'))
    ''')
    proc = subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert 'WORKERS 0 standalone' in proc.stdout

    # Web-Import ohne Modus startet genau einen Worker-Thread
    code2 = 'import threading, app; print("WORKERS", [t.name for t in threading.enumerate()].count("pcc-worker"))'
    proc2 = subprocess.run([sys.executable, '-c', code2], cwd=ROOT, env=env, capture_output=True,
                           text=True, timeout=60)
    assert proc2.returncode == 0, proc2.stderr
    assert 'WORKERS 1' in proc2.stdout
