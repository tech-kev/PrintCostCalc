import logging
import re
import ssl
import socket
import tempfile
import uuid
from datetime import datetime, timezone
from ftplib import FTP_TLS
from io import BytesIO

from models import Calculation, PrinterFile, PrinterProfile, Settings, User, db
from utils.calc_helpers import _recalculate
from utils.parser import _parse_3mf

logger = logging.getLogger(__name__)

# Während eines Drucks antwortet der Drucker teils langsam; 10 s reichten für den Handshake nicht immer.
CONNECT_TIMEOUT = 30


class PrinterRefused(ConnectionError):
    """Drucker antwortet auf Port 990 ohne TLS, meist mit „421 too many connections“.

    Sein FTP-Server gibt Sitzungen, die beim Handshake hängen geblieben sind, nicht mehr frei.
    Ist das Limit voll, hilft nur ein Neustart des Druckers.
    """

    def __init__(self):
        super().__init__('Drucker lehnt FTP-Verbindungen ab (zu viele offene Verbindungen) – '
                         'Drucker neu starten')


class BambuFTP(FTP_TLS):
    """Implicit FTPS client for Bambu Lab printers (port 990, TLS session reuse).

    Sicherheitshinweis: Bambu-Drucker nutzen ein selbstsigniertes Zertifikat ohne passenden
    Hostnamen, deshalb wird das Zertifikat nicht geprüft (CERT_NONE). Die Verbindung ist
    verschlüsselt, aber nicht gegen einen Angreifer im selben Netz (MITM) geschützt. Der Drucker
    sollte daher in einem vertrauenswürdigen LAN/VLAN hängen. Siehe README, Abschnitt Sicherheit.
    """

    def connect(self, host, port=990, timeout=CONNECT_TIMEOUT):
        self.host = host
        self.port = port
        self.timeout = timeout
        raw = socket.create_connection((host, port), timeout)
        self.af = raw.family
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.check_hostname = False
        self.context.verify_mode = ssl.CERT_NONE
        try:
            self.sock = self.context.wrap_socket(raw, server_hostname=host)
        except ssl.SSLError as e:
            raw.close()
            if getattr(e, 'reason', None) == 'WRONG_VERSION_NUMBER':
                raise PrinterRefused() from e
            raise
        except BaseException:
            raw.close()
            raise
        self.file = self.sock.makefile('r', encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def ntransfercmd(self, cmd, rest=None):
        conn, size = super(FTP_TLS, self).ntransfercmd(cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(
                conn, server_hostname=self.host,
                session=self.sock.session)
        return conn, size


def connect_to_printer(host, access_code):
    """Establish FTP connection to Bambu printer."""
    from utils.security import UnsafeTarget, check_host
    err = check_host(host)
    if err:
        raise UnsafeTarget(err)
    logger.debug("Connecting to printer at %s:990", host)
    ftp = BambuFTP()
    try:
        ftp.connect(host, port=990)
        ftp.login(user='bblp', passwd=access_code)
        ftp.prot_p()
    except BaseException:
        ftp.close()
        raise
    logger.info("Connected to printer at %s", host)
    return ftp


def close_connection(ftp):
    """Verbindung mit QUIT beenden, notfalls hart schließen.

    Der Drucker räumt Sitzungen ohne sauberes Ende nicht zuverlässig auf.
    """
    try:
        ftp.quit()
    except Exception:
        try:
            ftp.close()
        except Exception:
            pass


def list_printer_files(ftp):
    """List all .3mf files on the printer."""
    files = []
    try:
        names = ftp.nlst('/')
    except Exception as e:
        logger.error("Failed to list files on printer: %s", e)
        return files

    for name in names:
        if name.lower().endswith('.3mf'):
            size = None
            modified = None
            try:
                size = ftp.size(name)
            except Exception:
                pass
            try:
                resp = ftp.sendcmd('MDTM ' + name)
                # Response: "213 20260415123456"
                ts = resp.split()[1]
                modified = datetime(int(ts[0:4]), int(ts[4:6]), int(ts[6:8]),
                                    int(ts[8:10]), int(ts[10:12]), int(ts[12:14]),
                                    tzinfo=timezone.utc)
            except Exception:
                pass
            files.append({'filename': name, 'size': size, 'modified': modified})
    logger.info("Found %d .3mf files on printer", len(files))
    return files


def download_and_parse(ftp, remote_path):
    """Download a .3mf file from the printer and parse it.

    Die Datei landet in einer temporären Datei statt im Arbeitsspeicher – Projekte mit
    vielen Plates sind schnell mehrere hundert MB groß.
    """
    logger.debug("Downloading '%s' from printer", remote_path)
    with tempfile.TemporaryFile(prefix='pcc-3mf-') as tmp:
        ftp.retrbinary('RETR ' + remote_path, tmp.write, blocksize=64 * 1024)
        size = tmp.tell()
        tmp.seek(0)
        logger.debug("Downloaded '%s' (%d bytes), parsing", remote_path, size)
        return _parse_3mf(tmp)


def parse_spool_locations(filename):
    """Extract spool location numbers from filename pattern like '11+1+49_fuchs'."""
    basename = filename.rsplit('/', 1)[-1]
    basename = re.sub(r'\.(gcode\.3mf|3mf)$', '', basename, flags=re.IGNORECASE)
    m = re.match(r'^([\d+]+)_', basename)
    if m:
        parts = m.group(1).split('+')
        return [p.strip() for p in parts if p.strip()]
    return []


def job_name_from_filename(filename):
    """Extract clean job name from printer filename."""
    basename = filename.rsplit('/', 1)[-1]
    return re.sub(r'\.(gcode\.3mf|3mf)$', '', basename, flags=re.IGNORECASE)


def create_calculation_from_file(app, printer_file_id, spoolman_spools=None):
    """Create a Calculation from a PrinterFile. Returns calc id."""
    with app.app_context():
        pf = PrinterFile.query.get(printer_file_id)
        if not pf:
            logger.error("PrinterFile id=%s not found", printer_file_id)
            raise ValueError('PrinterFile not found')
        logger.info("Creating calculation from PrinterFile id=%s, filename='%s'", printer_file_id, pf.filename)

        settings = Settings.query.first()
        user_id = current_user_id(settings)

        calc = Calculation(user_id=user_id, status='confirmed')
        calc.uuid = str(uuid.uuid4())
        calc.job_name = job_name_from_filename(pf.filename)

        calc.printing_time_hours = pf.printing_time_hours or 0
        calc.printing_time_minutes = pf.printing_time_minutes or 0
        calc.filament_weight_grams = pf.filament_weight_grams or 0
        calc.filament_type = pf.filament_type or 'PLA'
        calc.preview_image = pf.preview_image

        # Apply default printer profile
        printer = PrinterProfile.query.filter_by(is_default=True).first()
        if printer:
            calc.printer_profile_id = printer.id
            calc.electricity_enabled = True
            calc.power_consumption = printer.power_consumption
            calc.energy_cost_per_kwh = printer.energy_cost_per_kwh
            calc.machine_enabled = True
            calc.machine_purchase_price = printer.purchase_price
            calc.machine_return_years = printer.investment_return_years
            calc.machine_daily_hours = printer.daily_usage_hours
            calc.machine_repair_percent = printer.repair_cost_percent

        # Match spools by location from filename
        locations = parse_spool_locations(pf.filename)
        filaments = []
        if locations and spoolman_spools:
            total_weight = calc.filament_weight_grams or 0
            matched_count = 0
            for loc in locations:
                for spool in spoolman_spools:
                    if str(spool.get('location', '')) == loc:
                        filaments.append({
                            'name': spool.get('name', ''),
                            'spool_price': float(spool.get('price', 0)),
                            'spool_weight': float(spool.get('spool_weight', 1000)),
                            'grams_used': 0,
                            'filament_type': spool.get('filament_type', 'PLA'),
                            'location': loc,
                        })
                        matched_count += 1
                        break
            # Distribute weight evenly as starting point
            if matched_count > 0 and total_weight > 0:
                per_spool = round(total_weight / matched_count, 2)
                for fil in filaments:
                    fil['grams_used'] = per_spool
        elif locations:
            # No Spoolman, create empty entries per location
            total_weight = calc.filament_weight_grams or 0
            per_spool = round(total_weight / len(locations), 2) if locations else 0
            for loc in locations:
                filaments.append({
                    'name': '',
                    'spool_price': 0,
                    'spool_weight': 1000,
                    'grams_used': per_spool,
                    'filament_type': calc.filament_type or 'PLA',
                    'location': loc,
                })

        if filaments:
            calc.filaments = filaments

        calc.markup_percent = settings.default_markup
        calc.vat_percent = settings.default_vat
        calc.prep_cost_per_hour = settings.default_prep_cost_per_hour
        calc.postprocessing_cost_per_hour = settings.default_postprocessing_cost_per_hour

        _recalculate(calc)
        db.session.add(calc)
        db.session.flush()

        pf.processed = True
        pf.calculation_id = calc.id
        db.session.commit()
        logger.info("Calculation id=%s created from PrinterFile id=%s", calc.id, printer_file_id)
        return calc.id


def current_user_id(settings):
    """Get the target user ID for new calculations."""
    user_id = getattr(settings, 'slicer_default_user_id', None)
    if not user_id:
        admin = User.query.filter_by(is_admin=True).first()
        user_id = admin.id if admin else User.query.first().id
    return user_id


def sync_printer_files(app):
    """Connect to printer, discover new files, download & store metadata."""
    with app.app_context():
        settings = Settings.query.first()
        if not settings or not settings.ftp_host or not settings.ftp_access_code:
            logger.warning("FTP sync skipped: not configured")
            return {'status': 'error', 'message': 'FTP nicht konfiguriert'}

        logger.info("Starting FTP sync with %s", settings.ftp_host)
        try:
            ftp = connect_to_printer(settings.ftp_host, settings.ftp_access_code)
        except Exception as e:
            logger.error("FTP connection to %s failed: %s", settings.ftp_host, e)
            msg = str(e) if isinstance(e, PrinterRefused) else f'Verbindung fehlgeschlagen: {e}'
            return {'status': 'error', 'message': msg}

        try:
            remote_files = list_printer_files(ftp)
            new_count = 0
            reparsed = 0
            just_tried = set()
            plan_spools = _plan_spools(settings)

            for rf in remote_files:
                existing = PrinterFile.query.filter_by(filename=rf['filename']).first()
                if not existing:
                    logger.info("New file discovered: '%s'", rf['filename'])
                    pf = PrinterFile(
                        filename=rf['filename'],
                        file_size=rf.get('size'),
                        modified_at=rf.get('modified'),
                    )
                    db.session.add(pf)
                    db.session.commit()
                    _plan_mark_pending(pf)
                    just_tried.add(rf['filename'])

                    # Download and parse metadata only (no calculation)
                    try:
                        parse_result = download_and_parse(ftp, rf['filename'])
                        pf.preview_image = parse_result.get('preview_image_base64')
                        pf.preview_images = parse_result.get('preview_images') or []
                        pf.printing_time_hours = int(parse_result.get('printing_time_hours') or 0)
                        pf.printing_time_minutes = int(parse_result.get('printing_time_minutes') or 0)
                        pf.filament_weight_grams = float(parse_result.get('filament_weight_grams') or 0)
                        pf.filament_type = parse_result.get('filament_type') or ''
                        db.session.commit()
                        new_count += 1
                        logger.info("Parsed '%s': %dh%dm, %.1fg %s",
                                    rf['filename'], pf.printing_time_hours,
                                    pf.printing_time_minutes, pf.filament_weight_grams,
                                    pf.filament_type)
                        _plan_ingest(pf, parse_result, plan_spools)
                    except Exception as e:
                        logger.error("Failed to parse '%s': %s", rf['filename'], e)
                        _plan_error(pf, e)

            # Druckplanung: Dateien, die nicht mehr auf dem Drucker liegen, markieren
            # (sie bleiben im Tool) und angeforderte Neu-Einlesungen erledigen.
            try:
                from utils.plan_store import mark_presence
                mark_presence([rf['filename'] for rf in remote_files])
                reparsed = _plan_reparse(ftp, {rf['filename'] for rf in remote_files} - just_tried, plan_spools)
            except Exception as e:
                db.session.rollback()
                logger.error("Druckplanung: Abgleich fehlgeschlagen: %s", e)
        except Exception as e:
            logger.error("FTP sync error: %s", e)
            return {'status': 'error', 'message': str(e)}
        finally:
            close_connection(ftp)

        logger.info("FTP sync completed: %d new files, %d re-parsed, %d total on printer",
                    new_count, reparsed, len(remote_files))
        return {'status': 'ok', 'new_files': new_count, 'total_files': len(remote_files),
                'reparsed': reparsed}


# ── Druckplanung ─────────────────────────────────────────────────────────

def _plan_spools(settings):
    """Spoolman-Spulen für die automatische Zuordnung (None, wenn nicht erreichbar)."""
    if not settings.spoolman_url:
        return None
    from utils.spoolman import get_spools_cached
    spools, err = get_spools_cached(settings.spoolman_url, max_age=0)
    if err:
        logger.warning("Druckplanung: %s – Zuordnung wird später nachgeholt", err)
        return None
    return spools


def _plan_mark_pending(pf):
    """Planer-Eintrag schon vor dem Parsen anlegen: Bricht das Einlesen ab, holt der
    nächste Sync es über needs_reparse (mit Versuchszähler) nach."""
    try:
        from utils.plan_store import ensure_plan_file
        plan_file = ensure_plan_file(pf)
        plan_file.needs_reparse = True
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        logger.error("Druckplanung: Eintrag für '%s' nicht angelegt: %s", pf.filename, e)


def _plan_ingest(pf, parse_result, spools):
    try:
        from utils.plan_store import ingest_parse_result
        ingest_parse_result(pf, parse_result, spools=spools)
    except Exception as e:
        db.session.rollback()
        logger.error("Druckplanung: Übernahme von '%s' fehlgeschlagen: %s", pf.filename, e)


def _plan_error(pf, error):
    try:
        from utils.plan_store import ensure_plan_file
        plan_file = ensure_plan_file(pf)
        plan_file.parse_error = str(error)[:1000]
        db.session.commit()
    except Exception:
        db.session.rollback()


MAX_PARSE_ATTEMPTS = 3


def _plan_reparse(ftp, present, spools):
    """Dateien mit needs_reparse erneut herunterladen und parsen (nur lesend).

    Vor jedem Versuch wird ein Zähler gespeichert. Bricht der Prozess beim Einlesen ab
    (z. B. Speichermangel), sieht der nächste Durchlauf den Zähler und überspringt die Datei
    nach MAX_PARSE_ATTEMPTS Versuchen – statt bei jedem Neustart wieder an ihr zu scheitern.
    """
    from models import PlanFile
    from utils.plan_store import ingest_parse_result
    ids = [row[0] for row in (db.session.query(PlanFile.id).join(PrinterFile)
                              .filter(PlanFile.needs_reparse.is_(True))
                              .order_by(PlanFile.parse_attempts, PlanFile.id).all())]
    done = 0
    for plan_file_id in ids:
        plan_file = db.session.get(PlanFile, plan_file_id)
        if plan_file is None:
            continue
        pf = plan_file.printer_file
        filename = pf.filename
        if filename not in present:
            continue
        if (plan_file.parse_attempts or 0) >= MAX_PARSE_ATTEMPTS:
            plan_file.needs_reparse = False
            plan_file.parse_error = (f'Einlesen nach {MAX_PARSE_ATTEMPTS} Versuchen abgebrochen '
                                     '(Datei zu groß oder beschädigt?). Mit „Neu einlesen“ erneut versuchen.')
            db.session.commit()
            logger.error("Druckplanung: '%s' übersprungen – Einlesen brach %d-mal ab", filename,
                         MAX_PARSE_ATTEMPTS)
            continue
        plan_file.parse_attempts = (plan_file.parse_attempts or 0) + 1
        db.session.commit()
        try:
            logger.info("Druckplanung: lese '%s' neu ein (Versuch %d)", filename, plan_file.parse_attempts)
            result = download_and_parse(ftp, filename)
            ingest_parse_result(pf, result, spools=spools)
            plan_file = db.session.get(PlanFile, plan_file_id)
            plan_file.parse_attempts = 0
            db.session.commit()
            done += 1
        except Exception as e:
            db.session.rollback()
            logger.error("Druckplanung: Neu einlesen von '%s' fehlgeschlagen: %s", filename, e)
            plan_file = db.session.get(PlanFile, plan_file_id)
            plan_file.parse_error = str(e)[:1000]
            db.session.commit()
        finally:
            # Vorschaubilder & Co. der eingelesenen Datei nicht über die ganze Schleife im Speicher halten
            db.session.expunge_all()
            result = None
    return done
