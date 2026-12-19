"""Demo-Daten für Screenshots/Handtests (synthetische 3MF-Dateien, keine echten Drucke).

    DATABASE_URL=sqlite:////tmp/demo.db PCC_WORKER_MODE=off python tests/demo/seed_app.py [spoolman-url]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault('PCC_WORKER_MODE', 'off')

from werkzeug.security import generate_password_hash  # noqa: E402

from app import app  # noqa: E402
from models import PlanProject, PrinterFile, Settings, User, db  # noqa: E402
from tests.fixtures.make_3mf import make_3mf  # noqa: E402
from utils.parser import _parse_3mf  # noqa: E402
from utils.plan_store import ingest_parse_result, queue_add  # noqa: E402

SPOOLMAN = sys.argv[1] if len(sys.argv) > 1 else ''


def fil(i, color, grams, material='PLA'):
    return {'id': i, 'type': material, 'color': color, 'used_g': grams, 'used_m': round(grams / 3, 2)}


FILES = [
    # dateiname, plates, projekt
    ('1_rot-stern.gcode.3mf', [{'index': 1, 'prediction': 2 * 3600, 'weight': 35, 'filaments': [fil(1, '#C02A20', 35)]}], 'Weihnachtsdeko'),
    ('2_gelb-stern.gcode.3mf', [{'index': 1, 'prediction': 5400, 'weight': 28, 'filaments': [fil(1, '#F2D040', 28)]}], 'Weihnachtsdeko'),
    ('3_gruen-baum.gcode.3mf', [{'index': 1, 'prediction': 3 * 3600, 'weight': 60, 'filaments': [fil(1, '#2F8A55', 60)]}], 'Weihnachtsdeko'),
    ('4_orange-kugel.gcode.3mf', [{'index': 1, 'prediction': 2700, 'weight': 18, 'filaments': [fil(1, '#F08A2A', 18)]}], 'Weihnachtsdeko'),
    ('5_schwarz-halter.gcode.3mf', [{'index': 1, 'prediction': 4 * 3600, 'weight': 85, 'filaments': [fil(1, '#1C1C1C', 85)]}], 'Ersatzteile'),
    ('5+1_schwarz-rot-schild.gcode.3mf', [{'index': 1, 'prediction': 7 * 3600 + 1800, 'weight': 140,
                                           'filaments': [fil(1, '#C12E1F', 30), fil(2, '#1A1A1A', 110)]}], 'Ersatzteile'),
    ('6+2_gelb-lila-drache.gcode.3mf', [{'index': 1, 'prediction': 6 * 3600 + 2700, 'weight': 160,
                                         'filaments': [fil(1, '#F4D03F', 90), fil(2, '#7B3FA0', 70)]}], None),
    ('11+5+1_fuchs.gcode.3mf', [
        {'index': 1, 'prediction': 3 * 3600 + 600, 'weight': 75, 'filaments': [fil(1, '#F28C28', 50), fil(2, '#F5F5F5', 20), fil(3, '#1A1A1A', 5)]},
        {'index': 3, 'prediction': 1800, 'weight': 9, 'filaments': [fil(2, '#F5F5F5', 9)]},
    ], 'Weihnachtsdeko'),
    ('benchy.gcode.3mf', [{'index': 1, 'prediction': 2400, 'weight': 14, 'filaments': [fil(1, '#F28C28', 14)]}], None),
    ('12+11_halterung-petg.gcode.3mf', [{'index': 1, 'prediction': 5 * 3600, 'weight': 120,
                                         'filaments': [fil(1, '#F2F2F2', 20), fil(2, '#2060C0', 100, 'PETG')]}], 'Ersatzteile'),
    ('1+2+3+4+5_regenbogen.gcode.3mf', [{'index': 1, 'prediction': 9 * 3600, 'weight': 200,
                                          'filaments': [fil(i, c, 40) for i, c in enumerate(['#C12E1F', '#F4D03F', '#2E8B57', '#F28C28', '#1A1A1A'], 1)]}], None),
    ('4_orange-hell.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 20, 'filaments': [fil(1, '#FFB870', 20)]}], None),
    # Zwei Slicer-Farbslots, die beide auf dieselbe Spule passen (Ort 6)
    ('6_lila-zwei-slots.gcode.3mf', [{'index': 1, 'prediction': 2 * 3600, 'weight': 40,
                                      'filaments': [fil(1, '#7B3FA0', 25), fil(2, '#7D41A3', 15)]}], 'Ersatzteile'),
    ('kalibrierung.gcode.3mf', [{'index': 1, 'prediction': 600, 'weight': 3, 'filaments': [fil(1, '#F5F5F5', 3)]}], None),
]

# Düse, für die geslicet wurde (wie Bambu Studio 2.x); Dateien ohne Eintrag: älterer Slicer ohne Angabe
NOZZLES = {
    'std': {'nozzle_diameters': '0.4', 'nozzle_volume_type': '0', 'nozzles': [('0.4', 'Standard')]},
    'hf': {'nozzle_diameters': '0.4', 'nozzle_volume_type': '1', 'nozzles': [('0.4', 'High Flow')]},
    '0.6hf': {'nozzle_diameters': '0.6', 'nozzle_volume_type': '1', 'nozzles': [('0.6', 'High Flow')]},
    '0.2': {'nozzle_diameters': '0.2', 'nozzle_volume_type': '0', 'nozzles': [('0.2', 'Standard')]},
}
NOZZLE_FOR = {'3_gruen-baum.gcode.3mf': 'hf', '5_schwarz-halter.gcode.3mf': 'hf',
              '1+2+3+4+5_regenbogen.gcode.3mf': '0.6hf', '4_orange-kugel.gcode.3mf': '0.2',
              'kalibrierung.gcode.3mf': None}
for _fname, _plates, _project in FILES:
    _kind = NOZZLE_FOR.get(_fname, 'std')
    for _plate in _plates:
        _plate.update(NOZZLES.get(_kind) or {})

with app.app_context():
    if not User.query.first():
        db.session.add(User(username='admin', password_hash=generate_password_hash('test1234'), is_admin=True))
    s = Settings.query.first() or Settings()
    s.spoolman_url = SPOOLMAN
    s.ftp_host = '192.0.2.10'
    s.ftp_access_code = 'DUMMYCODE'
    s.plan_mode = 'nacht'
    s.plan_absences = [{'name': 'Nacht', 'days': [0, 1, 2, 3, 4, 5, 6], 'start': '23:30', 'end': '05:00'},
                       {'name': 'Arbeit', 'days': [0, 1, 2, 3, 4], 'start': '05:50', 'end': '16:00',
                        'no_change_before': True}]
    db.session.add(s)
    db.session.commit()
    projects = {}
    for name, prio in [('Weihnachtsdeko', 'hoch'), ('Ersatzteile', 'normal')]:
        p = PlanProject.query.filter_by(name=name).first() or PlanProject(name=name, priority=prio,
                                                                          description=f'Demo-Projekt {name}')
        db.session.add(p)
        projects[name] = p
    db.session.commit()
    plate_ids = []
    for fname, plates, project in FILES:
        pf = PrinterFile.query.filter_by(filename='/' + fname).first()
        if not pf:
            pf = PrinterFile(filename='/' + fname, preview_images=[])
            db.session.add(pf)
            db.session.commit()
        result = _parse_3mf(make_3mf(plates))
        plan_file = ingest_parse_result(pf, result)
        plan_file.project_id = projects[project].id if project else None
        db.session.commit()
        plate_ids += [p.id for p in plan_file.plates]
    # Kalibrierung ausblenden, Benchy als gedruckt
    from utils.plan_store import set_plate_status
    for f in PrinterFile.query.all():
        if f.filename == '/kalibrierung.gcode.3mf':
            f.plan_file.archived = True
        if f.filename == '/benchy.gcode.3mf':
            set_plate_status(f.plan_file.plates[0], 'gedruckt')
        if f.filename == '/4_orange-kugel.gcode.3mf':
            f.plan_file.plates[0].quantity = 4
            f.plan_file.plates[0].note = 'Aufhänger nach dem Druck einkleben'
    db.session.commit()
    queue_add(plate_ids[:8])
    print('Demo-Daten angelegt:', len(FILES), 'Dateien')
