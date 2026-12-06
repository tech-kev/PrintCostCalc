"""Zuordnung Slicer-Filament ↔ Spoolman-Spule.

Dateinamen-Konvention "11+1+49_name.gcode.3mf": Die Nummern sind Spoolman-Orte
(location). Ihre REIHENFOLGE ist nicht verlässlich.

* Mit Nummern: Kandidaten sind die Spulen an diesen Orten. Zuordnung als optimales
  Matching (Hungarian): Material muss passen, Kosten = Farbabstand ΔE2000.
  ΔE ≤ Schwelle "sicher" → auto_sicher, sonst auto_unsicher.
* Ohne Nummern: nichts automatisch zuordnen, nur bis zu 3 Vorschläge
  (Material passt, ΔE ≤ Schwelle "unsicher").
"""
import re

from utils.colors import min_delta_e

BIG = 1e6
MISSING_COLOR_COST = 50.0


def material_key(material):
    """Vergleichsschlüssel fürs Material. Ein Zusatz nach "+" ist eine Variante des Grundmaterials:
    "PLA+WOOD" (Spoolman) = "PLA" (so meldet das AMS bzw. der Slicer PLA Wood), "PLA+" = "PLA".
    Mit Bindestrich bleibt es ein eigenes Material ("PLA-CF" braucht z. B. eine gehärtete Düse)."""
    base = (material or '').split('+', 1)[0]
    return re.sub(r'[^A-Z0-9]', '', base.upper())


def material_variant(material):
    """Zusatz nach "+" in Kleinbuchstaben ("PLA+WOOD" → "wood"), sonst ''."""
    parts = (material or '').split('+', 1)
    return re.sub(r'[^a-z0-9 ]', ' ', parts[1].lower()).strip() if len(parts) > 1 else ''


def parse_locations(filename):
    """'/11+1+49_fuchs.gcode.3mf' → ['11', '1', '49']."""
    basename = (filename or '').rsplit('/', 1)[-1]
    basename = re.sub(r'\.(gcode\.3mf|3mf|gcode)$', '', basename, flags=re.IGNORECASE)
    m = re.match(r'^(\d+(?:\+\d+)*)_', basename)
    if not m:
        return []
    out = []
    for part in m.group(1).split('+'):
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return out


def spool_colors(spool):
    return spool.get('colors') or ([spool['color_hex']] if spool.get('color_hex') else [])


def color_cost(color, spool):
    d = min_delta_e(color, spool_colors(spool))
    return MISSING_COLOR_COST if d is None else d


def hungarian(cost):
    """Minimale Zuordnung Zeilen → Spalten (len(cost) ≤ len(cost[0])). Gibt Spaltenindex je Zeile."""
    n = len(cost)
    if n == 0:
        return []
    m = len(cost[0])
    assert n <= m
    inf = float('inf')
    u = [0.0] * (n + 1)
    v = [0.0] * (m + 1)
    p = [0] * (m + 1)
    way = [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = inf
            j1 = 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    ans = [-1] * n
    for j in range(1, m + 1):
        if p[j]:
            ans[p[j] - 1] = j - 1
    return ans


def optimal_assignment(cost):
    """Hungarian auch für mehr Zeilen als Spalten (Rest bleibt -1). Kosten ≥ BIG = verboten."""
    n = len(cost)
    if n == 0:
        return []
    m = len(cost[0]) if cost[0] is not None else 0
    width = max(n, m)
    padded = [list(row) + [BIG] * (width - m) for row in cost]
    result = hungarian(padded)
    return [j if 0 <= j < m and cost[i][j] < BIG else -1 for i, j in enumerate(result)]


def suggestion_key(d, spool, needed_g=0.0, sure=10.0):
    """Sortierung für Vorschläge: Farbe (sicher passende gleichwertig), dann genug Rest,
    angebrochene Spule mit Ort vor neuer/verpackter Spule, dann weniger Rest zuerst aufbrauchen."""
    remaining = spool.get('remaining_weight') or 0
    enough = needed_g <= 0 or remaining >= needed_g
    has_location = bool(str(spool.get('location') or '').strip())
    return (0.0 if d <= sure else round(d, 1), not enough, not has_location, bool(spool.get('verpackt')),
            remaining if enough else -remaining, spool.get('id') or 0)


def suggestions_for(filament, spools, unsure, limit=3, exclude_ids=(), sure=10.0):
    """Bis zu `limit` Spulen: Material passt, Farbe nah (ΔE ≤ unsure)."""
    key = material_key(filament.get('material'))
    needed = filament.get('used_g') or 0.0
    out = []
    for s in spools:
        if s.get('archived') or s.get('id') in exclude_ids:
            continue
        if material_key(s.get('material')) != key:
            continue
        d = color_cost(filament.get('color'), s)
        if d <= unsure:
            out.append((suggestion_key(d, s, needed, sure), d, s))
    out.sort(key=lambda t: t[0])
    return [{'spool_id': s['id'], 'location': str(s.get('location') or ''), 'delta_e': round(d, 1)}
            for _, d, s in out[:limit]]


def match_filaments(filaments, spools, locations, sure=10.0, unsure=25.0):
    """Zuordnung für die Filamente einer Plate/Datei.

    filaments: [{'key': …, 'material': 'PLA', 'color': 'FF0000'}]
    spools:    Spoolman-Spulen (utils.spoolman._spool_to_dict)
    Rückgabe:  {key: {'state', 'spool_id', 'location', 'delta_e', 'suggestions'}}
    """
    result = {}
    active = [s for s in spools if not s.get('archived')]
    if locations:
        cands = sorted([s for s in active if str(s.get('location') or '').strip() in locations],
                       key=lambda s: (str(s.get('location')), s.get('id') or 0))
        cost = []
        for f in filaments:
            row = []
            fkey = material_key(f.get('material'))
            for s in cands:
                if fkey and material_key(s.get('material')) != fkey:
                    row.append(BIG)
                else:
                    row.append(color_cost(f.get('color'), s))
            cost.append(row)
        assign = optimal_assignment(cost) if cands else [-1] * len(filaments)
        for i, (f, j) in enumerate(zip(filaments, assign)):
            if j >= 0:
                s = cands[j]
                d = cost[i][j]
                result[f['key']] = {
                    'state': 'auto_sicher' if d <= sure else 'auto_unsicher',
                    'spool_id': s['id'], 'location': str(s.get('location') or ''),
                    'delta_e': round(d, 1), 'suggestions': [],
                }
        # Übrige Filamente (mehr Filamente als Orte): gleiche Spule darf mehrfach genutzt
        # werden, wenn die Farbe sicher passt (zwei Slicer-Filamente, eine Spule).
        for i, f in enumerate(filaments):
            if f['key'] in result:
                continue
            best = None
            for j, s in enumerate(cands):
                if cost[i][j] < BIG and cost[i][j] <= sure and (best is None or cost[i][j] < best[0]):
                    best = (cost[i][j], s)
            if best:
                result[f['key']] = {'state': 'auto_sicher', 'spool_id': best[1]['id'],
                                    'location': str(best[1].get('location') or ''),
                                    'delta_e': round(best[0], 1), 'suggestions': []}
            else:
                sugg = suggestions_for(f, active, unsure, sure=sure)
                result[f['key']] = {'state': 'vorschlag' if sugg else 'keine', 'spool_id': None,
                                    'location': '', 'delta_e': None, 'suggestions': sugg}
        return result

    for f in filaments:
        sugg = suggestions_for(f, active, unsure, sure=sure)
        result[f['key']] = {'state': 'vorschlag' if sugg else 'keine', 'spool_id': None,
                            'location': '', 'delta_e': None, 'suggestions': sugg}
    return result


def find_replacement(spool, needed_g, spools, unsure=25.0, exclude_ids=()):
    """Ersatzspule: gleiches Spoolman-Filament, sonst gleiches Material + nahe Farbe;
    anderer Ort, genug Rest. Gibt die beste Spule oder None."""
    if not spool:
        return None
    best = None
    for s in spools:
        if s.get('archived') or s.get('id') == spool.get('id') or s.get('id') in exclude_ids:
            continue
        if str(s.get('location') or '') == str(spool.get('location') or '') and spool.get('location'):
            continue
        if (s.get('remaining_weight') or 0) < needed_g:
            continue
        same_filament = spool.get('filament_id') is not None and s.get('filament_id') == spool.get('filament_id')
        if same_filament:
            score = (0, 0.0)
        else:
            if material_key(s.get('material')) != material_key(spool.get('material')):
                continue
            colors = spool_colors(spool)
            d = min(color_cost(c, s) for c in colors) if colors else MISSING_COLOR_COST
            if d > unsure:
                continue
            score = (1, d)
        key = (score, -(s.get('remaining_weight') or 0), s.get('id') or 0)
        if best is None or key < best[0]:
            best = (key, s)
    return best[1] if best else None
