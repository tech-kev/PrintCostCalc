"""Kalkulation aus einem Druckplanungs-Projekt vorbefüllen.

Summiert über alle nicht ausgeblendeten Dateien des Projekts die geplante Menge
(Plate × Anzahl): Druckzeit, Gewicht und Filamente. Filamente werden pro zugeordneter
Spoolman-Spule zusammengefasst; nicht zugeordnete nach Material + Farbe.
"""
from utils.colors import color_name, norm_hex
from utils.plan_match import match_filaments, material_key, parse_locations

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


class _FilamentSums:
    """Verbrauch pro Spoolman-Spule summieren; ohne Spule nach Material + Farbe."""

    def __init__(self, spools):
        self.by_id = {s['id']: s for s in spools or []}
        self.entries = {}

    def _add(self, key, make, grams):
        entry = self.entries.get(key)
        if entry is None:
            entry = self.entries[key] = make()
            entry['plan_key'] = key
        entry['grams_used'] += grams

    def add(self, spool_id, material, color, grams):
        if spool_id and spool_id in self.by_id:
            self._add(f'spool:{spool_id}', lambda: _spool_entry(self.by_id[spool_id]), grams)
        elif spool_id:
            self._add(f'spool:{spool_id}', lambda: _loose_entry(material, color, spool_id), grams)
        else:
            self._add(f'mat:{material_key(material)}:{norm_hex(color) or ""}',
                      lambda: _loose_entry(material, color), grams)

    def add_total(self, grams):
        """Plate ohne Filamentliste: nur das Gesamtgewicht ist bekannt."""
        self._add('mat::', lambda: _loose_entry('', ''), grams)

    def result(self):
        fil_list = [e for e in self.entries.values() if e['grams_used'] > 0]
        for e in fil_list:
            e['grams_used'] = round(e['grams_used'], 2)
        fil_list.sort(key=lambda e: (e.get('unassigned', False), -e['grams_used']))
        return fil_list


def project_calc_data(project, spools):
    """Werte für das Kalkulationsformular aus einem Projekt.

    spools: Spoolman-Spulen (inkl. archivierter – auch aufgebrauchte Spulen haben einen Preis).
    """
    plates = project_plates(project)
    seconds = 0
    prints = 0
    sums = _FilamentSums(spools)

    for plate in plates:
        qty = max(plate.quantity or 0, 0)
        if not qty:
            continue
        prints += qty
        seconds += (plate.print_seconds or 0) * qty
        if not plate.filaments:
            if plate.weight_g:
                sums.add_total(plate.weight_g * qty)
            continue
        for f in plate.filaments:
            sums.add(f.spoolman_spool_id, f.material, f.color, (f.used_g or 0) * qty)

    fil_list = sums.result()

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


def upload_calc_filaments(plates, filename, spools, sure=10.0, unsure=25.0):
    """Filamente einer hochgeladenen 3MF fürs Kalkulationsformular.

    Verbrauch pro Slicer-Filament aus den Plates (utils.parser.extract_plates). Die Orte
    im Dateinamen ("66+29+13_name.3mf") werden wie in der Druckplanung per Farbe und
    Material den Filamenten zugeordnet; ohne Orte bleiben die Filamente ohne Spule.
    """
    locations = parse_locations(filename)
    sums = _FilamentSums(spools)
    for plate in plates or []:
        fils = plate.get('filaments') or []
        if not fils:
            if plate.get('weight_g'):
                sums.add_total(plate['weight_g'])
            continue
        match = {}
        if locations and spools:
            match = match_filaments([dict(f, key=i) for i, f in enumerate(fils)], spools, locations,
                                    sure=sure, unsure=unsure)
        for i, f in enumerate(fils):
            sums.add((match.get(i) or {}).get('spool_id'), f.get('material'), f.get('color'),
                     f.get('used_g') or 0)
    return sums.result()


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
