"""Dateisperren (fcntl.flock) für Worker-Singleton und Migrationen."""
import fcntl
import os
from contextlib import contextmanager


class FileLock:
    """flock-basierte Sperre auf eine Datei.

    Die Sperre hängt an der offenen Datei. Stirbt der Prozess, gibt der Kernel
    sie automatisch frei – ein anderer Prozess kann dann übernehmen.
    """

    def __init__(self, path):
        self.path = path
        self._fd = None

    @property
    def held(self):
        return self._fd is not None

    def acquire(self, blocking=True):
        if self._fd is not None:
            return True
        os.makedirs(os.path.dirname(self.path) or '.', exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o664)
        try:
            flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
            fcntl.flock(fd, flags)
        except BlockingIOError:
            os.close(fd)
            return False
        except Exception:
            os.close(fd)
            raise
        # PID nur zur Diagnose in die Datei schreiben
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f'{os.getpid()}\n'.encode())
        except OSError:
            pass
        self._fd = fd
        return True

    def release(self):
        if self._fd is None:
            return
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        finally:
            os.close(self._fd)
            self._fd = None


@contextmanager
def file_lock(path):
    lock = FileLock(path)
    lock.acquire(blocking=True)
    try:
        yield lock
    finally:
        lock.release()
