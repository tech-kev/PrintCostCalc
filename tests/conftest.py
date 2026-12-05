"""Gemeinsame Test-Einrichtung.

Die App liest DATABASE_URL & Co. beim Import – deshalb werden die Umgebungs-
variablen hier gesetzt, bevor irgendein Test `app` importiert.
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix='pcc-test-')
os.environ.setdefault('PCC_INSTANCE_DIR', os.path.join(_TMP, 'instance'))
os.environ.setdefault('DATABASE_URL', 'sqlite:///' + os.path.join(_TMP, 'instance', 'test.db'))
os.environ.setdefault('PCC_WORKER_MODE', 'off')
os.environ.setdefault('SECRET_KEY', 'nur-fuer-tests-0123456789')

import pytest  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures')


@pytest.fixture(scope='session')
def flask_app():
    from app import app
    app.config['TESTING'] = True
    # CSRF prüfen eigene Tests (test_security.py); die übrigen posten ohne Token
    app.config['WTF_CSRF_ENABLED'] = False
    return app


@pytest.fixture
def app_ctx(flask_app):
    with flask_app.app_context():
        yield flask_app


@pytest.fixture
def client(flask_app):
    return flask_app.test_client()
