"""Druckplaner: Reihenfolge der Plates und AMS-Wechsel.

Modell
  * Ressourcen sind einzelne Spulen ("spool:<id>"). Nicht zugeordnete Filamente
    werden über Material + Farbe verschlüsselt ("mat:PLA:FF0000") und im Ergebnis
    als "nicht zugeordnet" markiert.
  * 1 AMS mit 4 Slots, keine externe Spule, eine Spule nie doppelt im AMS.
  * Plates mit mehr als 4 verschiedenen Spulen sind nicht planbar.

Wechselstrategie bei fester Reihenfolge: KTNS (Keep Tool Needed Soonest, Tang &
Denardo 1988) – muss ein Slot frei werden, fliegt die Spule, die am spätesten oder
nie wieder gebraucht wird. Für eine feste Reihenfolge ist das optimal.

Reihenfolge: Greedy (größte Überschneidung mit dem AMS-Inhalt) mit mehreren Starts,
danach lokale Suche (Insert, Swap, 2-opt, Or-opt) mit festem Bewertungsbudget –
deterministisch, unabhängig von der Rechnergeschwindigkeit.

Kosten
  * Modus "wechsel": Anzahl der Spuleneinlagen.
  * Modus "nacht":   zusätzlich Zeitachse ab jetzt (Druckdauer + Wechselzeit). Der Druck,
    der in ein Nachtfenster hineinläuft bzw. darin startet, soll mindestens X h dauern,
    sonst Strafkosten. Endet er vor Fensterende, wartet der nächste Druck bis
    Fensterende (es wird nachts niemand die Platte wechseln).
  * Priorität "dringend" steht hart vorne, "hoch" bekommt eine starke Positionsstrafe.
    Prioritäten übersteuern den Modus.
"""
import itertools
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

SLOTS = 4
HIGH_POSITION_WEIGHT = 2.0
NIGHT_PENALTY = 1.5
URGENT_VIOLATION = 1e6
# Bewertungsbudget der lokalen Suche: ~EVAL_WORK / Anzahl Plates Simulationen.
# Fest statt zeitbasiert, damit das Ergebnis auf jedem Rechner gleich ist.
EVAL_WORK = 320000


@dataclass
class Item:
    id: object
    label: str
    duration_s: int
    resources: list                      # verschiedene Ressourcen-Schlüssel
    grams: dict = field(default_factory=dict)
    priority: str = 'normal'
    preview: str = None
    meta: dict = field(default_factory=dict)


@dataclass
class Config:
    mode: str = 'wechsel'                # 'wechsel' | 'nacht'
    now: datetime = None
    night_start: time = time(22, 0)
    night_end: time = time(7, 0)
    night_min_s: int = 6 * 3600
    change_s: int = 300
    eval_budget: int = None             # None = EVAL_WORK / Anzahl Plates


def parse_hhmm(value, default):
    try:
        h, m = str(value).split(':')
        return time(int(h) % 24, int(m) % 60)
    except Exception:
        return default


def fmt_duration(seconds):
    seconds = int(round(seconds or 0))
    h, rem = divmod(seconds, 3600)
    m = rem // 60
    if h and m:
        return f'{h}h {m:02d}min'
    if h:
        return f'{h}h'
    return f'{m}min'


# ── Nachtfenster ─────────────────────────────────────────────────────────

def night_windows(now, start, end, days=60):
    """Liste (beginn, ende) der Nachtfenster ab dem Vortag."""
    if start == end:
        return []
    out = []
    base = datetime.combine(now.date() - timedelta(days=1), time(0, 0))
    for d in range(days + 2):
        day = base + timedelta(days=d)
        ws = datetime.combine(day.date(), start)
        we = datetime.combine(day.date(), end)
        if we <= ws:
            we += timedelta(days=1)
        out.append((ws, we))
    return out


# ── Simulation (KTNS) ────────────────────────────────────────────────────

class Problem:
    def __init__(self, items, initial_slots, config):
        self.items = items
        self.config = config
        self.initial = list(initial_slots or [])[:SLOTS]
        self.initial += [None] * (SLOTS - len(self.initial))
        self.needs = [tuple(sorted(set(it.resources))) for it in items]
        self.prio = [it.priority for it in items]
        self.urgent = [p == 'dringend' for p in self.prio]
        self.high = [p == 'hoch' for p in self.prio]
        self.durations = [max(0, int(it.duration_s or 0)) for it in items]
        self.evals = 0
        self.now = config.now or datetime.now()
        self.windows = []
        if config.mode == 'nacht':
            self.windows = night_windows(self.now, config.night_start, config.night_end,
                                         days=max(7, sum(self.durations) // 86400 + 7))
        self.win_s = [((a - self.now).total_seconds(), (b - self.now).total_seconds())
                      for a, b in self.windows]

    def simulate(self, order, substitutions=None, record=False, retire=()):
        """Kosten einer Reihenfolge (KTNS). Mit record=True zusätzlich die Schrittdetails.

        substitutions: {(position, alte_ressource): neue_ressource} für Ersatzspulen.
        """
        self.evals += 1
        all_needs = self.needs
        if substitutions:
            needs = []
            for pos, idx in enumerate(order):
                needs.append(tuple(sorted({substitutions.get((pos, r), r) for r in all_needs[idx]})))
        else:
            needs = [all_needs[idx] for idx in order]

        positions = {}
        for pos, need in enumerate(needs):
            for r in need:
                lst = positions.get(r)
                if lst is None:
                    positions[r] = [pos]
                else:
                    lst.append(pos)

        slots = list(self.initial)
        insertions = 0
        swaps = 0
        steps = [] if record else None
        ins_counts = []
        cost = 0.0
        seen_normal = False
        urgent, high = self.urgent, self.high
        inf = float('inf')
        for pos, idx in enumerate(order):
            need = needs[pos]
            if urgent[idx]:
                if seen_normal:
                    cost += URGENT_VIOLATION
            else:
                seen_normal = True
            if high[idx]:
                cost += HIGH_POSITION_WEIGHT * pos
            actions = [] if record else None
            n_in = 0
            for r in need:
                if r in slots:
                    continue
                if None in slots:
                    target = slots.index(None)
                else:
                    best_key = None
                    target = -1
                    best_nu = None
                    for sl in range(SLOTS):
                        cur = slots[sl]
                        if cur in need:
                            continue
                        lst = positions.get(cur)
                        nu = None
                        if lst:
                            k = bisect_right(lst, pos)
                            if k < len(lst):
                                nu = lst[k]
                        far = inf if nu is None else nu
                        # Gleichstand: ausgetauschte (leere) Spulen, dann unbekannte Belegung zuerst
                        if cur in retire:
                            tie = 0
                        elif isinstance(cur, str) and cur.startswith('unknown:'):
                            tie = 1
                        else:
                            tie = 2
                        key = (-far, tie, sl)
                        if best_key is None or key < best_key:
                            best_key, target, best_nu = key, sl, nu
                    if record:
                        actions.append({'type': 'out', 'slot': target, 'res': slots[target],
                                        'next_use': best_nu})
                    swaps += 1
                slots[target] = r
                insertions += 1
                n_in += 1
                if record:
                    actions.append({'type': 'in', 'slot': target, 'res': r})
            ins_counts.append(n_in)
            if record:
                steps.append({'pos': pos, 'idx': idx, 'need': need, 'actions': actions,
                              'ams_after': list(slots)})
        cost += insertions

        night_bad = 0
        night_flags = None
        timeline = None
        if self.windows or record:
            timeline, night_bad, night_flags = self._timeline(order, ins_counts)
            if self.config.mode == 'nacht':
                cost += NIGHT_PENALTY * night_bad
        if not record:
            return cost
        base = self.now
        return {'cost': cost, 'insertions': insertions, 'swaps': swaps, 'steps': steps,
                'timeline': [(base + timedelta(seconds=a), base + timedelta(seconds=b)) for a, b in timeline],
                'night_bad': night_bad, 'night_flags': night_flags}

    def _timeline(self, order, ins_counts):
        """Start/Ende je Schritt in Sekunden ab jetzt. Im Nachtmodus mit Warten bis Fensterende."""
        change_s = self.config.change_s
        durations = self.durations
        windows = self.win_s
        night_min = self.config.night_min_s
        t = 0.0
        out = []
        flags = []
        night_bad = 0
        handled = -1          # Index des letzten Fensters, dessen Nachtdruck feststeht
        wi = 0
        nw = len(windows)
        for pos, idx in enumerate(order):
            start = t + change_s * ins_counts[pos]
            dur = durations[idx]
            night = None
            if nw:
                while wi < nw and windows[wi][1] <= start:
                    wi += 1
                if wi < nw and windows[wi][0] <= start and wi <= handled:
                    # Nachtdruck dieses Fensters läuft schon → bis Fensterende warten
                    start = windows[wi][1]
                    wi += 1
                    while wi < nw and windows[wi][1] <= start:
                        wi += 1
                end = start + dur
                if wi < nw and wi > handled and start < windows[wi][1] and end > windows[wi][0]:
                    handled = wi
                    ok = dur >= night_min
                    if not ok:
                        night_bad += 1
                    night = {'ok': ok}
            else:
                end = start + dur
            out.append((start, end))
            flags.append(night)
            t = end
        return out, night_bad, flags


def _greedy(problem, first=None):
    """Greedy: nächste Plate mit den wenigsten fehlenden Spulen bzw. größter Überschneidung."""
    n = len(problem.items)
    remaining = list(range(n))
    order = []
    loaded = [s for s in problem.initial if s is not None]
    recent = {r: i for i, r in enumerate(loaded)}
    tick = len(loaded)
    if first is not None:
        remaining.remove(first)
        order.append(first)
        for r in problem.needs[first]:
            if r not in loaded:
                loaded.append(r)
            recent[r] = tick
            tick += 1
    while remaining:
        urgent_left = [i for i in remaining if problem.urgent[i]]
        pool = urgent_left or remaining
        best = None
        for i in pool:
            need = problem.needs[i]
            missing = sum(1 for r in need if r not in loaded)
            overlap = len(need) - missing
            # Plates, deren Spulen auch andere offene Plates brauchen, eher früh
            key = (missing, -overlap, 0 if problem.high[i] else 1, i)
            if best is None or key < best[0]:
                best = (key, i)
        i = best[1]
        remaining.remove(i)
        order.append(i)
        for r in problem.needs[i]:
            if r not in loaded:
                if len(loaded) >= SLOTS:
                    # LRU unter den nicht benötigten
                    cand = [x for x in loaded if x not in problem.needs[i]]
                    victim = min(cand, key=lambda x: recent.get(x, -1))
                    loaded.remove(victim)
                loaded.append(r)
            recent[r] = tick
            tick += 1
    return order


def _local_search(problem, order, budget):
    """Insert-, Swap-, 2-opt- und Or-opt-Nachbarschaften, first improvement."""
    best_cost = problem.simulate(order)
    n = len(order)
    if n < 2:
        return order, best_cost
    improved = True
    while improved and problem.evals < budget:
        improved = False
        # Insert (Plate an andere Position)
        for i in range(n):
            for j in range(n):
                if i == j or problem.evals >= budget:
                    continue
                cand = order[:i] + order[i + 1:]
                cand.insert(j, order[i])
                c = problem.simulate(cand)
                if c < best_cost - 1e-9:
                    order, best_cost, improved = cand, c, True
                    break
            if improved:
                break
        if improved:
            continue
        # Or-opt (Block aus 2–3 Plates verschieben)
        for size in (2, 3):
            for i in range(n - size + 1):
                block = order[i:i + size]
                rest = order[:i] + order[i + size:]
                for j in range(len(rest) + 1):
                    if j == i or problem.evals >= budget:
                        continue
                    cand = rest[:j] + block + rest[j:]
                    c = problem.simulate(cand)
                    if c < best_cost - 1e-9:
                        order, best_cost, improved = cand, c, True
                        break
                if improved:
                    break
            if improved:
                break
        if improved:
            continue
        # Swap
        for i in range(n - 1):
            for j in range(i + 1, n):
                if problem.evals >= budget:
                    break
                cand = list(order)
                cand[i], cand[j] = cand[j], cand[i]
                c = problem.simulate(cand)
                if c < best_cost - 1e-9:
                    order, best_cost, improved = cand, c, True
                    break
            if improved:
                break
        if improved:
            continue
        # 2-opt (Abschnitt umdrehen)
        for i in range(n - 1):
            for j in range(i + 2, n + 1):
                if problem.evals >= budget:
                    break
                cand = order[:i] + order[i:j][::-1] + order[j:]
                c = problem.simulate(cand)
                if c < best_cost - 1e-9:
                    order, best_cost, improved = cand, c, True
                    break
            if improved:
                break
    return order, best_cost


def optimize(problem, base_order=None):
    """Beste gefundene Reihenfolge (Liste von Item-Indizes) und Kosten."""
    n = len(problem.items)
    if n == 0:
        return [], 0.0
    budget = problem.config.eval_budget or max(2000, EVAL_WORK // max(n, 8))
    starts = []
    # Die gespeicherte Reihenfolge zuerst: bei gleichen Kosten bleibt der Plan stabil
    # (neue Plates werden "angehängt" statt alles umzuwerfen).
    if base_order is not None:
        starts.append(list(base_order))
    starts.append(_greedy(problem))
    # Mehrere Greedy-Starts (jede Plate einmal vorne), begrenzt für große Pläne
    first_candidates = list(range(n)) if n <= 30 else []
    for f in first_candidates:
        if problem.urgent[f] or not any(problem.urgent):
            starts.append(_greedy(problem, first=f))
    seen = set()
    scored = []
    for s in starts:
        key = tuple(s)
        if key in seen:
            continue
        seen.add(key)
        scored.append((problem.simulate(s), len(scored), s))
    scored.sort(key=lambda t: (t[0], t[1]))
    best_order, best_cost = scored[0][2], scored[0][0]
    # Lokale Suche auf den besten Startlösungen; das Budget wird aufgeteilt
    tops = scored[:4]
    share = max(1, (budget - problem.evals) // max(1, len(tops)))
    for cost, _, s in tops:
        limit = min(budget, problem.evals + share)
        o, c = _local_search(problem, list(s), limit)
        if c < best_cost - 1e-9:
            best_order, best_cost = o, c
    return best_order, best_cost


def brute_force(problem):
    """Exaktes Optimum durch Ausprobieren aller Reihenfolgen (nur für kleine Tests)."""
    n = len(problem.items)
    best = None
    for perm in itertools.permutations(range(n)):
        c = problem.simulate(list(perm))
        if best is None or c < best[0] - 1e-9:
            best = (c, list(perm))
    return best[1], best[0]


# ── Öffentliche Schnittstelle ────────────────────────────────────────────

def plan(items, resources, initial_slots, config, base_order=None, replacement_for=None):
    """Plan berechnen.

    items:          [Item]
    resources:      {key: {'label', 'short', 'color', 'material', 'remaining', 'assigned'}}
    initial_slots:  4 Einträge: Ressourcen-Schlüssel, 'unknown:<n>' oder None (leer)
    replacement_for(key, needed_g) → (neuer_key, resource_info) | None
    """
    config.now = config.now or datetime.now()
    plannable, unplannable = [], []
    for it in items:
        distinct = sorted(set(it.resources))
        if len(distinct) > SLOTS:
            unplannable.append({'item': it, 'reason':
                                f'benötigt {len(distinct)} verschiedene Spulen – das AMS hat nur {SLOTS} Slots'})
        else:
            it.resources = distinct
            plannable.append(it)

    problem = Problem(plannable, initial_slots, config)
    base = None
    if base_order is not None:
        pos = {it.id: i for i, it in enumerate(plannable)}
        base = [pos[x] for x in base_order if x in pos]
        base += [i for i in range(len(plannable)) if i not in base]
    order, _ = optimize(problem, base)

    # Spulen, die laut Prognose nicht reichen → Ersatzspule ab dem Schritt einplanen
    substitutions = {}
    warnings = []
    retire = set()
    res_info = dict(resources)
    used_total = {}
    for key, info in resources.items():
        rem = info.get('remaining')
        if rem is None:
            continue
        cum = 0.0
        for pos, idx in enumerate(order):
            g = plannable[idx].grams.get(key, 0.0) if key in plannable[idx].resources else 0.0
            if g <= 0:
                continue
            if cum + g > rem + 1e-6:
                needed = sum(plannable[i].grams.get(key, 0.0) for i in order[pos:])
                repl = replacement_for(key, needed) if replacement_for else None
                label = info.get('label', key)
                if pos == 0:
                    reach = 'reicht nicht für Schritt 1'
                else:
                    reach = f'reicht nur bis Schritt {pos}'
                if repl:
                    new_key, new_info = repl
                    res_info[new_key] = new_info
                    retire.add(key)
                    for p2 in range(pos, len(order)):
                        if key in plannable[order[p2]].resources:
                            substitutions[(p2, key)] = new_key
                    warnings.append({'type': 'spule_reicht_nicht', 'resource': key, 'step': pos + 1,
                                     'replacement': new_key,
                                     'text': f'{label} {reach} → vor Schritt {pos + 1} '
                                             f'{new_info.get("label", new_key)} einlegen'})
                else:
                    warnings.append({'type': 'spule_reicht_nicht', 'resource': key, 'step': pos + 1,
                                     'replacement': None,
                                     'text': f'{label} {reach} (es fehlen ca. {needed - (rem - cum):.0f} g) '
                                             f'– keine Ersatzspule gefunden'})
                break
            cum += g
        used_total[key] = cum

    sim = problem.simulate(order, substitutions=substitutions or None, record=True, retire=retire)
    replaced = {w['replacement']: w['resource'] for w in warnings if w.get('replacement')}
    steps = _describe(problem, plannable, order, sim, res_info, config, retire, replaced)

    # Gramm pro Spule gegen den Rest
    grams = {}
    for pos, idx in enumerate(order):
        it = plannable[idx]
        for r in it.resources:
            key = substitutions.get((pos, r), r)
            grams[key] = grams.get(key, 0.0) + it.grams.get(r, 0.0)
    gram_rows = []
    for key, g in sorted(grams.items(), key=lambda kv: res_info.get(kv[0], {}).get('label', kv[0])):
        info = res_info.get(key, {})
        rem = info.get('remaining')
        gram_rows.append({'resource': key, 'label': info.get('label', key), 'color': info.get('color'),
                          'needed': round(g, 1), 'remaining': rem,
                          'ok': None if rem is None else g <= rem + 1e-6,
                          'assigned': info.get('assigned', True)})

    total_s = 0
    if sim['timeline']:
        total_s = int((sim['timeline'][-1][1] - config.now).total_seconds())
    return {
        'steps': steps,
        'unplannable': [{'id': u['item'].id, 'label': u['item'].label, 'reason': u['reason'],
                         'item': u['item']} for u in unplannable],
        'warnings': warnings,
        'totals': {
            'duration_s': total_s,
            'print_s': sum(problem.durations),
            'insertions': sim['insertions'],
            'swaps': sim['swaps'],
            'night_bad': sim['night_bad'],
            'grams': gram_rows,
        },
        'cost': sim['cost'],
        'order': [plannable[i].id for i in order],
        'resources': res_info,
    }


def _res_text(res_info, key):
    if key is None:
        return 'leer'
    if isinstance(key, str) and key.startswith('unknown:'):
        return f'unbekannte Belegung (Slot {int(key.split(":")[1]) + 1})'
    return res_info.get(key, {}).get('label', key)


def _res_short(res_info, key):
    if key is None:
        return 'leer'
    if isinstance(key, str) and key.startswith('unknown:'):
        return 'unbekannt'
    return res_info.get(key, {}).get('name', res_info.get(key, {}).get('label', key))


def _res_name(res_info, key):
    """Kurzname für Begründungen, z. B. 'Gelb (Ort 2)'."""
    if key is None or (isinstance(key, str) and key.startswith('unknown:')):
        return _res_short(res_info, key)
    info = res_info.get(key, {})
    name = info.get('name') or info.get('label') or key
    loc = info.get('location')
    return f'{name} (Ort {loc})' if loc else name


def _describe(problem, items, order, sim, res_info, config, retire=(), replaced=None):
    replaced = replaced or {}
    steps = []
    raw = sim['steps']
    # Befüllung: Erst-Einlagen in anfangs leere Slots auf Schritt 1 vorziehen
    initially_empty = {s for s in range(SLOTS) if problem.initial[s] is None}
    first_fill = {}
    for st in raw:
        for a in st['actions']:
            if (a['type'] == 'in' and a['slot'] in initially_empty and a['slot'] not in first_fill
                    and a['res'] not in replaced):
                first_fill[a['slot']] = (st['pos'], a)
            elif a['type'] == 'out':
                initially_empty.discard(a['slot'])
            if a['type'] == 'in' and a['res'] in replaced:
                initially_empty.discard(a['slot'])
    prefetch = []
    for slot, (pos, a) in sorted(first_fill.items()):
        if pos > 0:
            prefetch.append((pos, a))
    moved = {(pos, a['slot']) for pos, a in prefetch}

    # Zeitachse aus den angezeigten Aktionen (Befüllung zählt in Schritt 1)
    shown_ins = [sum(1 for a in st['actions'] if a['type'] == 'in' and (st['pos'], a['slot']) not in moved)
                 for st in raw]
    if shown_ins:
        shown_ins[0] += len(prefetch)
    tl, _, night_flags = problem._timeline(order, shown_ins)
    base = problem.now
    ams = list(problem.initial)
    for st in raw:
        pos, idx = st['pos'], st['idx']
        it = items[idx]
        actions = [a for a in st['actions'] if (pos, a['slot']) not in moved or a['type'] != 'in']
        fill = []
        if pos == 0:
            fill = [a for _, a in prefetch]
            actions = list(actions) + fill
        for a in actions:
            if a['type'] == 'in':
                ams[a['slot']] = a['res']
            elif a['type'] == 'out':
                ams[a['slot']] = None
        reasons = []
        outs = [a for a in actions if a['type'] == 'out']
        ins = [a for a in actions if a['type'] == 'in']
        parts = []
        for a in outs:
            parts.append(f'{_res_text(res_info, a["res"])} raus')
        for a in ins:
            parts.append(f'{_res_text(res_info, a["res"])} rein (Slot {a["slot"] + 1})')
        for a in outs:
            name = _res_name(res_info, a['res'])
            if a['res'] in retire:
                reasons.append(f'{name} raus, weil die Spule laut Prognose nicht mehr reicht')
            elif isinstance(a['res'], str) and a['res'].startswith('unknown:'):
                reasons.append(f'Slot {a["slot"] + 1} raus, weil die Belegung unbekannt ist und der Slot gebraucht wird')
            elif a.get('next_use') is None:
                reasons.append(f'{name} raus, weil im Plan nicht mehr gebraucht')
            else:
                reasons.append(f'{name} raus, weil erst wieder in Schritt {a["next_use"] + 1} gebraucht')
        for a in ins:
            if a['res'] in replaced:
                reasons.append(f'{_res_name(res_info, a["res"])} als Ersatz für '
                               f'{_res_name(res_info, replaced[a["res"]])}, die nicht mehr reicht')
        if pos == 0 and fill:
            reasons.append('Befüllung des AMS für die nächsten Schritte')
        if pos > 0:
            prev_need = set(raw[pos - 1]['need'])
            shared = [r for r in st['need'] if r in prev_need]
            if shared and not ins:
                names = ' + '.join(_res_short(res_info, r) for r in shared)
                reasons.append(f'direkt nach Schritt {pos}, weil beide {names} nutzen')
            elif shared:
                names = ' + '.join(_res_short(res_info, r) for r in shared)
                reasons.append(f'nach Schritt {pos}, weil {names} schon im AMS ist')
        if it.priority == 'dringend':
            reasons.append('nach vorne wegen Priorität dringend')
        elif it.priority == 'hoch':
            reasons.append('nach vorne wegen Priorität hoch')
        warns = []
        night = night_flags[pos] if night_flags else None
        if night and config.mode == 'nacht':
            if night['ok']:
                reasons.append(f'Nachtdruck, {fmt_duration(it.duration_s)}')
            else:
                warns.append(f'Läuft in die Nacht, dauert aber nur {fmt_duration(it.duration_s)} '
                             f'(Ziel ≥ {fmt_duration(config.night_min_s)})')
        unassigned = [r for r in st['need'] if not res_info.get(r, {}).get('assigned', True)]
        if unassigned:
            warns.append('nicht zugeordnet: ' + ', '.join(_res_text(res_info, r) for r in unassigned))
        start, end = base + timedelta(seconds=tl[pos][0]), base + timedelta(seconds=tl[pos][1])
        steps.append({
            'n': pos + 1,
            'item': it,
            'id': it.id,
            'label': it.label,
            'duration_s': it.duration_s,
            'start': start,
            'end': end,
            'actions': actions,
            'action_text': ', '.join(parts) if parts else 'keine AMS-Änderung',
            'ams_after': list(ams),
            'need': list(st['need']),
            'reasons': reasons,
            'warnings': warns,
            'night': bool(night and night['ok'] and config.mode == 'nacht'),
        })
    return steps
