"""Kalkulation aus einem Druckplanungs-Projekt vorbefüllen.

Summiert über alle nicht ausgeblendeten Dateien des Projekts die geplante Menge
(Plate × Anzahl): Druckzeit, Gewicht und Filamente. Filamente werden pro zugeordneter
Spoolman-Spule zusammengefasst; nicht zugeordnete nach Material + Farbe.
"""
from utils.colors import color_name, norm_hex
from utils.plan_match import material_key

MAX_PREVIEWS = 8


def project_plates(project):
    """Plates der nicht ausgeblendeten Dateien in Anzeige-Reihenfolge."""
    files = sorted((f for f in project.files if not f.archived), key=lambda f: (f.sort_order, f.id))
    return [p for f in files for p in f.plates]


def _spool_entry(spool):
    weight = spool.get('spool_weight') or 1000
    return {
        'name': spool.get('name') or f"Spule #{spool.get('id')}",
        'filament_type': spool.get('material') or 'PLA',
        'grams_used': 0,
        'spool_price': float(spool.get('price') or 0),
        'spool_weight': float(weight),
        'location': str(spool.get('location') or ''),
        'color': norm_hex(spool.get('color_hex')) or '',
    }


def _loose_entry(material, color, spool_id=None):
    color = norm_hex(color) or ''
    if spool_id:
        name = f'Spule #{spool_id} (nicht in Spoolman)'
    else:
        name = ' '.join(x for x in (material, color_name(color) if color else '') if x) or 'Unbekanntes Filament'
    return {
        'name': name,
        'filament_type': material or 'PLA',
        'grams_used': 0,
        'spool_price': 0,
        'spool_weight': 1000,
        'location': '',
        'color': color,
        'unassigned': True,
    }


def project_calc_data(project, spools):
    """Werte für das Kalkulationsformular aus einem Projekt.

    spools: Spoolman-Spulen (inkl. archivierter – auch aufgebrauchte Spulen haben einen Preis).
    """
    by_id = {s['id']: s for s in spools or []}
    plates = project_plates(project)
    seconds = 0
    prints = 0
    filaments = {}

    def add(key, make, grams):
        entry = filaments.get(key)
        if entry is None:
            entry = filaments[key] = make()
            entry['plan_key'] = key
        entry['grams_used'] += grams

    for plate in plates:
        qty = max(plate.quantity or 0, 0)
        if not qty:
            continue
        prints += qty
        seconds += (plate.print_seconds or 0) * qty
        if not plate.filaments:
            if plate.weight_g:
                add('mat::', lambda: _loose_entry('', ''), plate.weight_g * qty)
            continue
        for f in plate.filaments:
            grams = (f.used_g or 0) * qty
            sid = f.spoolman_spool_id
            if sid and sid in by_id:
                add(f'spool:{sid}', lambda s=by_id[sid]: _spool_entry(s), grams)
            elif sid:
                add(f'spool:{sid}', lambda f=f, sid=sid: _loose_entry(f.material, f.color, sid), grams)
            else:
                color = norm_hex(f.color) or ''
                add(f'mat:{material_key(f.material)}:{color}',
                    lambda f=f: _loose_entry(f.material, f.color), grams)

    fil_list = [e for e in filaments.values() if e['grams_used'] > 0]
    for e in fil_list:
        e['grams_used'] = round(e['grams_used'], 2)
    fil_list.sort(key=lambda e: (e.get('unassigned', False), -e['grams_used']))

    previews = []
    for plate in plates:
        if len(previews) >= MAX_PREVIEWS:
            break
        if plate.quantity and plate.has_preview and plate.preview_image:
            previews.append(plate.preview_image)

    minutes_total = round(seconds / 60)
    return {
        'job_name': project.name,
        'printing_time_hours': minutes_total // 60,
        'printing_time_minutes': minutes_total % 60,
        'filament_weight_grams': round(sum(e['grams_used'] for e in fil_list), 2),
        'filaments': fil_list,
        'preview_images': previews,
        'plate_count': sum(1 for p in plates if p.quantity),
        'print_count': prints,
        'unassigned_count': sum(1 for e in fil_list if e.get('unassigned')),
    }


def merge_filaments(old, new):
    """Beim Aktualisieren: für weiterhin nicht zugeordnete Filamente die von Hand
    eingetragenen Werte (Name, Preis, Spulengewicht, Typ) behalten."""
    manual = {f.get('plan_key'): f for f in old or [] if isinstance(f, dict) and f.get('plan_key')}
    out = []
    for f in new:
        prev = manual.get(f['plan_key'])
        if f.get('unassigned') and prev:
            f = dict(f)
            for k in ('name', 'spool_price', 'spool_weight', 'filament_type'):
                if prev.get(k) not in (None, ''):
                    f[k] = prev[k]
            if f['spool_price']:
                f.pop('unassigned', None)
        out.append(f)
    return out
