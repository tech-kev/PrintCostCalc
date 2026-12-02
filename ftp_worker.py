"""Eigenständiger Worker-Prozess (printsync.service).

Startet denselben Hintergrund-Worker wie die Web-App. Durch die Dateisperre
instance/worker.lock läuft trotzdem immer nur genau ein Worker: Hält der
Web-Prozess die Sperre schon, wartet dieser Prozess und übernimmt erst, wenn der
Halter wegfällt.
"""
import logging
import os

# Muss vor dem Import von app gesetzt werden, damit der Import keinen zweiten Worker startet.
os.environ['PCC_WORKER_MODE'] = 'standalone'

from app import app  # noqa: E402
from utils.worker import run_worker_forever  # noqa: E402

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(name)s] %(levelname)s %(message)s')
logger = logging.getLogger(__name__)


def main():
    logger.info("PrintSync-Prozess gestartet (PID %s)", os.getpid())
    run_worker_forever(app, process_name='printsync')


if __name__ == '__main__':
    main()
