"""Erzeugt einen SQL-Dump einer Datenbank, wie sie eine ältere Version anlegt.

Aufruf (im Checkout der alten Version, z. B. per git worktree):
    PCC_SRC=/pfad/zum/alten/checkout python generate_legacy_db.py ausgabe.sql

Die alte App wird importiert (legt Schema + ALTERs an), dann werden Testdaten
über die alten Modelle eingefügt und alles per iterdump() als SQL geschrieben.
Es werden ausschließlich Dummy-Werte verwendet (keine echten Zugangsdaten).
"""
import os
import sqlite3
import sys
import tempfile
import threading

src = os.environ['PCC_SRC']
out = sys.argv[1]
tmp = tempfile.mkdtemp()
db_path = os.path.join(tmp, 'legacy.db')
os.environ['DATABASE_URL'] = 'sqlite:///' + db_path
sys.path.insert(0, src)

# Alte Versionen starten beim Import einen Sync-Thread – der ist hier harmlos
# (FTP-Sync ist in den Testdaten deaktiviert), wird aber unterdrückt.
_orig_start = threading.Thread.start
threading.Thread.start = lambda self: None if self.name == 'ftp-sync-worker' else _orig_start(self)

from app import app  # noqa: E402
from models import Calculation, PrinterFile, PrinterProfile, Settings, User, db  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

with app.app_context():
    admin = User(username='admin', password_hash=generate_password_hash('test1234'), is_admin=True)
    db.session.add(admin)
    db.session.add(Settings(spoolman_url='http://spoolman.invalid:7912', ftp_host='192.0.2.10',
                            ftp_access_code='DUMMYCODE', ftp_sync_enabled=False, currency='€'))
    p = PrinterProfile(name='Testdrucker P1S', is_default=True, purchase_price=799, power_consumption=120)
    db.session.add(p)
    db.session.commit()
    c1 = Calculation(user_id=admin.id, job_name='Benchy', printer_profile_id=p.id,
                     printing_time_hours=1, printing_time_minutes=20, filament_weight_grams=14.5,
                     total_price=3.5, filaments=[{'name': 'PLA Rot', 'spool_price': 20, 'spool_weight': 1000,
                                                  'grams_used': 14.5, 'filament_type': 'PLA', 'location': '11'}])
    c2 = Calculation(user_id=admin.id, job_name='Multicolor Fuchs', printing_time_hours=5,
                     filament_weight_grams=120, total_price=12.9,
                     filaments=[{'name': 'PLA Orange', 'spool_price': 22, 'spool_weight': 1000, 'grams_used': 80,
                                 'filament_type': 'PLA', 'location': '11'},
                                {'name': 'PLA Weiß', 'spool_price': 22, 'spool_weight': 1000, 'grams_used': 30,
                                 'filament_type': 'PLA', 'location': '1'},
                                {'name': 'PLA Schwarz', 'spool_price': 22, 'spool_weight': 1000, 'grams_used': 10,
                                 'filament_type': 'PLA', 'location': '49'}],
                     other_costs=[{'name': 'Magnete', 'cost': 1.2}])
    db.session.add_all([c1, c2])
    db.session.commit()
    db.session.add(PrinterFile(filename='/11+1+49_fuchs.gcode.3mf', processed=True, calculation_id=c2.id,
                               printing_time_hours=5, filament_weight_grams=120, filament_type='PLA',
                               preview_images=[]))
    db.session.add(PrinterFile(filename='/benchy.gcode.3mf', printing_time_hours=1, printing_time_minutes=20,
                               filament_weight_grams=14.5, filament_type='PLA', preview_images=[]))
    db.session.commit()

conn = sqlite3.connect(db_path)
with open(out, 'w', encoding='utf-8') as f:
    for line in conn.iterdump():
        f.write(line + '\n')
conn.close()
print('geschrieben:', out)
