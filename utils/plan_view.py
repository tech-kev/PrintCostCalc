"""Aufbereitung der Druckplanung für die Oberfläche (Ordneransicht und Planer)."""
from datetime import datetime, timedelta, timezone

from models import PlanFile, PlanPlate, PlanProject, PrinterFile, db
from utils import plan_store as store

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


def local_now(settings):
    tzname = getattr(settings, 'plan_timezone', None) or 'Europe/Berlin'
    if ZoneInfo:
        try:
            return datetime.now(ZoneInfo(tzname)).replace(tzinfo=None)
        except Exception:
            pass
    return datetime.now()


def to_local(dt, settings):
    """UTC (naiv, aus der DB) → lokale Zeit (naiv)."""
    if dt is None:
        return None
    tzname = getattr(settings, 'plan_timezone', None) or 'Europe/Berlin'
    if ZoneInfo:
        try:
            return dt.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tzname)).replace(tzinfo=None)
        except Exception:
            pass
    return dt


def spool_map(spools):
    return {s['id']: s for s in spools or []}


# ── Ordneransicht ────────────────────────────────────────────────────────

FILTERS = {
    'alle': 'Alle',
    'offen': 'Offen',
    'gedruckt': 'Gedruckt',
    'unsicher': 'Unsicher zugeordnet',
    'fehlt': 'Nicht mehr auf Drucker',
}


def file_matches_filter(pf, flt):
    if flt == 'offen':
        return any(store.plate_is_open(p) or p.status == 'druckt' for p in pf.plates) or not pf.plates
    if flt == 'gedruckt':
        return any(p.status == 'gedruckt' for p in pf.plates)
    if flt == 'unsicher':
        return any(f.match_state in ('auto_unsicher', 'vorschlag', 'keine')
                   for p in pf.plates for f in p.filaments)
    if flt == 'fehlt':
        return not pf.on_printer
    return True


def overview(project_sel='alle', flt='offen', show_archive=False):
    projects = PlanProject.query.order_by(PlanProject.sort_order, PlanProject.id).all()
    files = (PlanFile.query.join(PrinterFile)
             .order_by(PlanFile.sort_order, PrinterFile.modified_at.desc().nullslast(), PlanFile.id.desc()).all())
    active_files = [f for f in files if not f.archived]
    proj_rows = []
    for p in projects:
        if p.archived and not show_archive:
            continue
        pfiles = [f for f in files if f.project_id == p.id and f.archived == bool(show_archive)]
        stats = store.project_stats([f for f in files if f.project_id == p.id])
        proj_rows.append({'project': p, 'stats': stats, 'count': len(pfiles)})
    unsorted_files = [f for f in files if f.project_id is None]
    unsorted = {'stats': store.project_stats(unsorted_files),
                'count': len([f for f in unsorted_files if f.archived == bool(show_archive)])}

    if project_sel == 'unsortiert':
        sel_files = unsorted_files
    elif project_sel not in (None, '', 'alle'):
        try:
            pid = int(project_sel)
        except ValueError:
            pid = None
        sel_files = [f for f in files if f.project_id == pid]
    else:
        sel_files = files
    # Archivansicht zeigt nur archivierte Dateien, die normale Ansicht nur aktive
    shown = [f for f in sel_files if f.archived == bool(show_archive) and file_matches_filter(f, flt)]
    return {
        'projects': proj_rows,
        'unsorted': unsorted,
        'all_stats': store.project_stats(active_files),
        'files': shown,
        'pending_reparse': sum(1 for f in files if f.needs_reparse),
    }


# ── Planer ───────────────────────────────────────────────────────────────

def plate_label(plate):
    name = store.display_name(plate.file.printer_file.filename)
    if len(plate.file.plates) > 1:
        return f'{name} – Plate {plate.plate_index}'
    return name


def available_plates():
    """Alle offenen (auch abgebrochenen) Plates nicht archivierter Dateien."""
    plates = (PlanPlate.query.join(PlanFile)
              .filter(PlanFile.archived.is_(False), PlanPlate.status.in_(store.OPEN_STATES)).all())
    return plates
