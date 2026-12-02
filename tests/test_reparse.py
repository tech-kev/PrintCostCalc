"""Einlesen großer Dateien: Speicherverbrauch, Versuchszähler, Vorschau-Route."""
import base64
import json
import os
import sqlite3
import tempfile
import tracemalloc
import zipfile

import pytest
from werkzeug.security import generate_password_hash

from tests.conftest import FIXTURES
from tests.fixtures.make_3mf import png, slice_info
from utils.parser import _parse_3mf

PLATES = [{'index': 1, 'prediction': 7200, 'weight': 50,
           'filaments': [{'id': 1, 'type': 'PLA', 'color': '#FF0000', 'used_g': 50, 'used_m': 16}]}]


def big_3mf(path, gcode_mb=60):
    """3MF mit riesigem G-Code (komprimiert klein, entpackt gcode_mb MB)."""
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('Metadata/slice_info.config', slice_info(PLATES))
        zf.writestr('Metadata/plate_1.png', png((10, 20, 30)))
        line = b'G1 X10.000 Y10.000 E0.1234 ; ' + b'x' * 40 + b'\n'
        with zf.open('Metadata/plate_1.gcode', 'w', force_zip64=True) as f:
            f.write(b'; HEADER_BLOCK_START\n; total estimated time: 2h 0m 0s\n; HEADER_BLOCK_END\n')
            chunk = line * 10000
            for _ in range(gcode_mb * 1024 * 1024 // len(chunk)):
                f.write(chunk)


def test_large_gcode_is_not_loaded_into_memory(tmp_path):
    path = tmp_path / 'gross.gcode.3mf'
    big_3mf(path, gcode_mb=60)
    tracemalloc.start()
    with open(path, 'rb') as f:
        result = _parse_3mf(f)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 15 * 1024 * 1024, f'Speicherspitze {peak / 1e6:.1f} MB'
    assert result['printing_time_hours'] == 2 and result['filament_weight_grams'] == 50
    assert result['plates'][0]['filaments'][0]['color'] == 'FF0000'


def test_gcode_head_still_used_without_slice_info(tmp_path):
    path = tmp_path / 'alt.3mf'
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('Metadata/plate_1.gcode', '; total estimated time: 1h 5m 0s\n; total filament weight [g] : 12.5\n'
                    '; filament_type = PETG\n' + 'G1 X1\n' * 1000)
    with open(path, 'rb') as f:
        r = _parse_3mf(f)
    assert (r['printing_time_hours'], r['printing_time_minutes'], r['filament_weight_grams'], r['filament_type']) == \
        (1, 5, 12.5, 'PETG')


class FakeFTP:
    """Liefert Dateien wie der Drucker (nur lesend)."""

    def __init__(self, files):
        self.files = files
        self.retrieved = []

    def nlst(self, path):
        return list(self.files)

    def size(self, name):
        return len(self.files[name])

    def sendcmd(self, cmd):
        return '213 20261201120000'

    def retrbinary(self, cmd, callback, blocksize=8192):
        name = cmd.split(' ', 1)[1]
        self.retrieved.append(name)
        data = self.files[name]
        if isinstance(data, Exception):
            raise data
        for i in range(0, len(data), blocksize):
            callback(data[i:i + blocksize])

    def quit(self):
        pass


def test_download_uses_temporary_file(tmp_path):
    from tests.fixtures.make_3mf import make_3mf
    from utils.ftp_sync import download_and_parse
    ftp = FakeFTP({'/a.gcode.3mf': make_3mf(PLATES)})
    result = download_and_parse(ftp, '/a.gcode.3mf')
    assert result['plates'][0]['print_seconds'] == 7200


@pytest.fixture
def db_reset(app_ctx, monkeypatch):
    import utils.spoolman as sm
    from models import (PlanFile, PlanPlate, PlanPlateFilament, PlanPrintEvent, PlanProject, PlanQueueEntry,
                        PrinterFile, Settings, User, db)
    for model in (PlanPrintEvent, PlanQueueEntry, PlanPlateFilament, PlanPlate, PlanFile, PlanProject, PrinterFile):
        model.query.delete()
    s = Settings.query.first() or Settings()
    s.ftp_host, s.ftp_access_code, s.spoolman_url = '192.0.2.10', 'DUMMYCODE', ''
    db.session.add(s)
    if not User.query.filter_by(username='admin').first():
        db.session.add(User(username='admin', password_hash=generate_password_hash('test1234'), is_admin=True))
    db.session.commit()
    sm.clear_cache()
    return db


def run_sync(flask_app, monkeypatch, files):
    import utils.ftp_sync as fs
    ftp = FakeFTP(files)
    monkeypatch.setattr(fs, 'connect_to_printer', lambda host, code: ftp)
    return fs.sync_printer_files(flask_app), ftp


def test_new_file_gets_plan_entry_before_parsing(db_reset, flask_app, monkeypatch):
    """Bricht das Parsen ab, existiert der Eintrag trotzdem und wartet auf das Neu-Einlesen."""
    from models import PlanFile, PrinterFile, db
    import utils.ftp_sync as fs
    monkeypatch.setattr(fs, '_parse_3mf', lambda data: (_ for _ in ()).throw(RuntimeError('kaputt')))
    result, ftp = run_sync(flask_app, monkeypatch, {'/kaputt.gcode.3mf': b'egal'})
    assert result['status'] == 'ok'
    assert ftp.retrieved == ['/kaputt.gcode.3mf'], 'im selben Sync nicht gleich nochmal laden'
    db.session.expire_all()
    pf = PrinterFile.query.filter_by(filename='/kaputt.gcode.3mf').one()
    plan_file = PlanFile.query.filter_by(printer_file_id=pf.id).one()
    assert plan_file.needs_reparse


def test_attempt_counter_is_saved_before_download_and_skips_after_three(db_reset, flask_app, monkeypatch):
    from models import PlanFile, PrinterFile, db
    from tests.fixtures.make_3mf import make_3mf
    import utils.ftp_sync as fs
    pf = PrinterFile(filename='/tumbler.gcode.3mf', preview_images=[])
    db.session.add(pf)
    db.session.commit()
    plan_file = PlanFile(printer_file=pf, needs_reparse=True, parse_attempts=0)
    db.session.add(plan_file)
    db.session.commit()
    db_path = flask_app.config['SQLALCHEMY_DATABASE_URI'].replace('sqlite:///', '')

    seen = []
    real = fs.download_and_parse

    def spy(ftp, name):
        # Zähler muss schon gespeichert sein (ein Absturz während des Downloads zählt mit)
        seen.append(sqlite3.connect(db_path).execute(
            'select parse_attempts from plan_file where id=?', (plan_file.id,)).fetchone()[0])
        return real(ftp, name)
    monkeypatch.setattr(fs, 'download_and_parse', spy)
    run_sync(flask_app, monkeypatch, {'/tumbler.gcode.3mf': make_3mf(PLATES)})
    assert seen == [1]
    db.session.expire_all()
    plan_file = PlanFile.query.filter_by(printer_file_id=pf.id).one()
    assert not plan_file.needs_reparse and plan_file.parse_attempts == 0 and plan_file.plates

    # Simulierter wiederholter Absturz: Zähler steht schon auf 3 → überspringen, nicht laden
    plan_file.needs_reparse, plan_file.parse_attempts = True, 3
    db.session.commit()
    _, ftp = run_sync(flask_app, monkeypatch, {'/tumbler.gcode.3mf': make_3mf(PLATES)})
    assert ftp.retrieved == []
    db.session.expire_all()
    plan_file = PlanFile.query.filter_by(printer_file_id=pf.id).one()
    assert not plan_file.needs_reparse and 'abgebrochen' in plan_file.parse_error


def test_preview_route_and_no_inline_images(db_reset, flask_app, client):
    from models import PrinterFile, db
    from tests.fixtures.make_3mf import make_3mf
    from utils.plan_store import ingest_parse_result
    pf = PrinterFile(filename='/bild.gcode.3mf', preview_images=[])
    db.session.add(pf)
    db.session.commit()
    plan_file = ingest_parse_result(pf, _parse_3mf(make_3mf(PLATES, png_for={1: (1, 2, 3)})))
    plate_id = plan_file.plates[0].id
    client.post('/login', data={'username': 'admin', 'password': 'test1234'})
    html = client.get('/plan?filter=alle').get_data(as_text=True)
    assert 'data:image' not in html and f'/plan/vorschau/{plate_id}.png' in html
    r = client.get(f'/plan/vorschau/{plate_id}.png')
    assert r.status_code == 200 and r.mimetype == 'image/png' and r.data == png((1, 2, 3))
    assert 'max-age' in r.headers.get('Cache-Control', '')
    client.post('/api/plan/queue', json={'action': 'add_all'})
    assert 'data:image' not in client.get('/plan/planner').get_data(as_text=True)
