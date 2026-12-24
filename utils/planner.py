"""Druckplaner: Reihenfolge der Plates und AMS-Wechsel.

Modell
  * Ressourcen sind einzelne Spulen ("spool:<id>"). Nicht zugeordnete Filamente
    werden über Material + Farbe verschlüsselt ("mat:PLA:FF0000") und im Ergebnis
    als "nicht zugeordnet" markiert.
  * 1 AMS mit 4 Slots, keine externe Spule, eine Spule nie doppelt im AMS.
  * Plates mit mehr als 4 verschiedenen Spulen sind nicht planbar.
  * Externe Spulen (z. B. TPU, resources[key]['external']) belegen keinen AMS-Slot. Solche Plates
    plant der Planer nicht selbst ein – erst, wenn sie an einer Position fixiert sind.
  * Düse: Jedes Plate kann eine Düse haben (Item.nozzle = (Durchmesser, Flussart), siehe utils/nozzle.py),
    eingebaut ist immer genau eine (Config.nozzle zu Beginn). Passt die eingebaute nicht zur Plate, steht
    vor dem Druck ein Düsenwechsel. Plates ohne Angabe passen zu jeder Düse, eine unbekannte eingebaute
    Düse passt zu allem; fehlt die Flussart, zählt nur der Durchmesser. Ob gewechselt wird, hängt allein
    von der Reihenfolge ab (nicht von den Slot-Entscheidungen) und wird je Reihenfolge einmal bestimmt.

Wechselstrategie bei fester Reihenfolge: KTNS (Keep Tool Needed Soonest, Tang &
Denardo 1988) – muss ein Slot frei werden, fliegt die Spule, die am spätesten oder
nie wieder gebraucht wird. Für eine feste Reihenfolge ist das optimal.

Reihenfolge: Greedy (größte Überschneidung mit dem AMS-Inhalt) mit mehreren Starts, im Modus
"nacht" zusätzlich ein zeitbewusster Start (füllt die Lücke bis zur nächsten Abwesenheit bzw.
überbrückt sie mit wenig Leerlauf), danach lokale Suche (Insert, Swap, 2-opt, Or-opt) mit festem
Bewertungsbudget – deterministisch, unabhängig von der Rechnergeschwindigkeit. Kopien derselben
Plate sind austauschbar: gleiche Klassenfolge = gleiche Kosten, nur einmal bewertet.

Zeitachse
  * Abwesenheiten (Wochenplan, z. B. Nacht 23:30–05:00 täglich, Arbeit 05:50–16:00 Mo–Fr):
    Ein Druck startet nur, wenn jemand da ist – Spulenwechsel inklusive, sie müssen vor
    Beginn der Abwesenheit erledigt sein. Endet ein Druck während einer Abwesenheit, steht
    der Drucker bis zu deren Ende still (Leerlauf).
  * Ein Düsenwechsel zählt zur Wechselzeit des Schritts (Config.nozzle_change_s): Er liegt direkt vor dem
    Start, braucht Anwesenheit und muss vor der nächsten Abwesenheit fertig sein. Vorziehen lässt er sich
    nie – die Düse wird vom Druck davor gebraucht.

Kosten
  * Anzahl der Spuleneinlagen.
  * Gesamtdauer bis zum Ende des letzten Drucks (= Leerlauf + Wechselzeiten):
      Modus "nacht" ("Abwesenheiten nutzen"): ein Spulenwechsel ist `change_value_s`
      Leerlauf wert – lange Drucke wandern dadurch von selbst in Nacht und Arbeitszeit.
      Modus "wechsel": nur als Gleichstandsregel.
  * Anzahl der Düsenwechsel, je Wechsel `nozzle_weight` Spuleneinlagen – dadurch stehen Drucke mit gleicher
    Düse von selbst zusammen. In einer "keine Wechsel davor"-Zone kommt NOCHANGE_PENALTY × `nozzle_weight` dazu
    (wie bei Spulen: je Einlage NOCHANGE_PENALTY). Mit Gewicht 0 zählt nur noch seine Zeit (Modus "nacht").
  * Priorität "dringend" steht hart vorne, "niedrigst" hart am Ende. "hoch" zieht nach vorne,
    "niedrig" nach hinten – weich: eine Position ist einen halben bzw. einen viertel Spulenwechsel
    wert, Wechsel werden dafür also nicht in Serie erkauft. Die harten Regeln zählen je Plate, das
    falsch davor bzw. dahinter steht – so wirken sie auch hinter einem fixierten Plate noch.
  * Fixierte Plates (Item.pin) stehen fest an ihrer Position; optimiert wird nur der Rest.
  * Stabilität: Die gespeicherte Reihenfolge bleibt, solange eine andere nicht deutlich besser ist
    (STABILITY_MARGIN). Sonst springt der Plan bei jedem Aufruf, weil sich mit der Uhrzeit die
    Gesamtdauer jeder Reihenfolge minimal verschiebt.
"""
import itertools
import random
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from utils.nozzle import as_key, compatible, nozzle_label

SLOTS = 4
# "hoch"/"niedrig": Kosten je Position (1.0 = ein Spulenwechsel bzw. change_value_s Leerlauf)
HIGH_POSITION_WEIGHT = 0.5
LOW_POSITION_WEIGHT = 0.25
URGENT_VIOLATION = 1e6
# Modus "wechsel": Gesamtdauer nur als Gleichstandsregel (100 h ≈ 0,04 Einlagen)
TIME_TIEBREAK_PER_S = 1e-7
# So viel muss eine andere Reihenfolge besser sein, damit die gespeicherte verlassen wird
# (ein halber Spulenwechsel; im Modus "nacht" mit Standardwert 30 min Leerlauf)
STABILITY_MARGIN = 0.5
# Spulenwechsel direkt vor einer Abwesenheit mit "keine Wechsel davor" (z. B. morgens vor der Arbeit):
# Zusatzkosten je Einlage – weich, damit der Planer notfalls trotzdem wechselt
NOCHANGE_PENALTY = 1.5
NOCHANGE_LOOKBACK = timedelta(hours=2)
# Reicht eine Spule mitten in einem Druck nicht mehr, kommt die Nachfüllspule dazu ins AMS
# (Auto-Nachfüllen) – so wird die alte aufgebraucht. Darunter lohnt es nicht, die alte extra einzulegen:
# gleich tauschen. Liegt sie schon im AMS, bleibt sie trotzdem drin und wird leer gedruckt (Waage ist ungenau).
MIN_LEFTOVER_G = 2.0
# Reicht auch die Nachfüllspule nicht, bekommt sie ihrerseits eine – höchstens so oft hintereinander
MAX_REFILL_CHAIN = 3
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
    pin: int = None                      # feste Position (0-basiert) oder None
    external: list = field(default_factory=list)   # Ressourcen als externe Spule (ohne AMS-Slot)
    nozzle: tuple = None                 # Düse (Durchmesser, Flussart) aus utils.nozzle; None = passt zu jeder


@dataclass
class Config:
    mode: str = 'wechsel'                # 'wechsel' | 'nacht' (= Abwesenheiten nutzen)
    now: datetime = None
    # Serien: [{'name': 'Nacht', 'days': [0..6] (Mo=0), 'start': time, 'end': time, 'no_change_before': bool,
    #           'valid_from'/'valid_until': date|None, 'skip': [date]}], einmalige: siehe absence_dates
    absences: list = field(default_factory=list)
    change_s: int = 300
    change_value_s: int = 3600          # so viel Leerlauf ist ein Spulenwechsel wert
    step_offset: int = 0                # angezeigte Schrittnummern verschieben (1 = laufender Druck ist Schritt 1)
    eval_budget: int = None             # None = EVAL_WORK / Anzahl Plates
    stability_margin: float = STABILITY_MARGIN   # gespeicherte Reihenfolge nur bei klarer Verbesserung verlassen
    # Laufender Druck: `now` ist sein Ende, er läuft seit `running_s` Sekunden davor. Slots, deren Spule er
    # nicht nutzt (running_needs), können währenddessen schon umgerüstet werden ("jetzt schon rein").
    running_s: int = 0
    running_needs: frozenset = frozenset()
    # Düsenwechsel: eingebaute Düse zu Beginn (None = unbekannt → passt), Zeit je Wechsel und Kosten je
    # Wechsel in Spulenwechseln (0 = anzeigen, aber nicht bündeln)
    nozzle: tuple = None
    nozzle_change_s: int = 0
    nozzle_weight: float = 0.0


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


# ── Abwesenheiten ────────────────────────────────────────────────────────

WEEKDAYS = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So']


def without_pause(ws, we, pause_from, pause_until):
    """Abwesenheit [ws, we) ohne den Zeitraum, in dem sie vorübergehend deaktiviert ist.

    pause_from None = schon jetzt pausiert; ohne pause_until keine Pause."""
    if pause_until is None or pause_until <= ws or (pause_from is not None and pause_from >= we):
        return [(ws, we)]
    parts = []
    if pause_from is not None and pause_from > ws:
        parts.append((ws, pause_from))
    if pause_until < we:
        parts.append((pause_until, we))
    return parts


def absence_dates(a, first, days):
    """Termine einer Abwesenheit [(beginn, ende)] mit Beginn in den `days` Tagen ab `first` (date).

    Einmalige Abwesenheiten ('once': True) haben konkrete Zeitpunkte als start/end und zählen, sobald sie den
    Zeitraum berühren. Serien laufen je Wochentag; über Mitternacht zählt der Tag des Beginns. Sie gelten nur
    von valid_from bis valid_until (jeweils einschließlich, None = offen), Tage in `skip` entfallen."""
    start, end = a.get('start'), a.get('end')
    if a.get('once'):
        lo = datetime.combine(first, time())
        ok = start and end and end > start and end > lo and start < lo + timedelta(days=days)
        return [(start, end)] if ok else []
    if start is None or end is None or start == end:
        return []
    out = []
    for d in range(days):
        day = first + timedelta(days=d)
        if (day.weekday() not in (a.get('days') or range(7)) or day in (a.get('skip') or ())
                or (a.get('valid_from') and day < a['valid_from'])
                or (a.get('valid_until') and day > a['valid_until'])):
            continue
        ws, we = datetime.combine(day, start), datetime.combine(day, end)
        out.append((ws, we if we > ws else we + timedelta(days=1)))
    return out


def active_parts(a, ws, we):
    """Teile eines Termins, in denen die Abwesenheit wirklich gilt: ohne Pause (pause_from–pause_until, nur
    Serien) und ohne kurzes Anwesenheitsfenster („Bin da“, present_from–present_until)."""
    parts = [(ws, we)] if a.get('once') else without_pause(ws, we, a.get('pause_from'), a.get('pause_until'))
    return [x for ps, pe in parts for x in without_pause(ps, pe, a.get('present_from'), a.get('present_until'))]


def absence_intervals(now, absences, days=14):
    """Konkrete Abwesenheiten [(beginn, ende, name)] ab dem Vortag, überlappende zusammengefasst.
    Während einer Pause fällt die Abwesenheit weg, angeschnittene Termine werden gekürzt (active_parts)."""
    base = now.date() - timedelta(days=1)
    raw = [(ps, pe, a.get('name') or 'Abwesend') for a in absences or []
           for ws, we in absence_dates(a, base, days + 2) for ps, pe in active_parts(a, ws, we)]
    raw.sort()
    out = []
    for ws, we, name in raw:
        if out and ws <= out[-1][1]:
            ps, pe, pn = out[-1]
            names = pn if name in pn.split(' + ') else f'{pn} + {name}'
            out[-1] = (ps, max(pe, we), names)
        else:
            out.append((ws, we, name))
    return out


def nochange_zones(now, absences, days=14):
    """Zeiträume direkt vor Abwesenheiten mit 'no_change_before' (z. B. morgens vor der Arbeit):
    vom Ende der vorherigen Abwesenheit (höchstens 2 h zurück) bis zum Beginn. [(von, bis, name)]
    Geht eine Abwesenheit nach dem Anwesenheitsfenster von „Bin da“ weiter, ist das kein neuer Beginn –
    sonst wäre gerade dann kein Wechsel erlaubt, wenn jemand dafür am Drucker steht."""
    flagged = [a for a in absences or [] if a.get('no_change_before')]
    if not flagged:
        return []
    every = absence_intervals(now, absences, days)
    starts = {iv for iv in absence_intervals(now, flagged, days)}
    resumed = {a.get('present_until') for a in absences or []} - {None}
    out = []
    for ws, we, name in starts:
        if ws in resumed:
            continue
        prev_end = max([e for s0, e, _ in every if e <= ws] or [ws - NOCHANGE_LOOKBACK])
        zs = max(prev_end, ws - NOCHANGE_LOOKBACK)
        if zs < ws:
            out.append((zs, ws, name))
    return sorted(out)


# ── Simulation (KTNS) ────────────────────────────────────────────────────

class Problem:
    def __init__(self, items, initial_slots, config, resources=None, replacement_for=None, buffer_for=None):
        self.items = items
        self.config = config
        self.initial = list(initial_slots or [])[:SLOTS]
        self.initial += [None] * (SLOTS - len(self.initial))
        self.needs = [tuple(sorted(set(it.resources))) for it in items]
        # Nachfüllspulen in der Optimierung: Kann eine Spule knapp werden, rechnet jede Bewertung die Ersetzungen
        # mit (Extra-Einlage, freier Slot für beide). Die Ersatzspule je Spule wird nur einmal gesucht.
        self.resources = resources or {}
        self.buffer_for = buffer_for
        self._repl_raw, self._repl_cache = replacement_for, {}
        self.refill = False
        if resources:
            total = {}
            for it in items:
                for k, g in (it.grams or {}).items():
                    total[k] = total.get(k, 0.0) + (g or 0.0)
            for k, g in total.items():
                rem = (resources.get(k) or {}).get('remaining')
                buf = max(0.0, float(buffer_for(k) or 0.0)) if buffer_for else 0.0
                if rem is not None and g > rem - buf + 1e-6:
                    self.refill = True
                    break
        # Laufender Druck (Fenster [-running_s, 0) vor `now`): belegte und unbekannte Slots dürfen nicht raus
        self.running_s = max(0, int(config.running_s or 0))
        self.running_block = set(config.running_needs or ()) | {
            k for k in self.initial if isinstance(k, str) and k.startswith('unknown:')}
        self.prio = [it.priority for it in items]
        self.urgent = [p == 'dringend' for p in self.prio]
        self.high = [p == 'hoch' for p in self.prio]
        self.low = [p == 'niedrig' for p in self.prio]
        self.lowest = [p == 'niedrigst' for p in self.prio]
        self.durations = [max(0, int(it.duration_s or 0)) for it in items]
        self.evals = 0
        self.exhausted = False
        self.now = config.now or datetime.now()
        # Horizont: Druckzeit plus Reserve für Leerlauf (Nächte, Arbeitstage) – mindestens zwei Wochen
        horizon = max(14, 3 * (sum(self.durations) // 86400) + 7)
        self.windows = absence_intervals(self.now, config.absences, days=horizon)
        self.win_s = [((a - self.now).total_seconds(), (b - self.now).total_seconds())
                      for a, b, _ in self.windows if b > self.now]
        self.win_names = [n for a, b, n in self.windows if b > self.now]
        self.win_starts = [a for a, _ in self.win_s]
        all_zones = nochange_zones(self.now, config.absences, days=horizon)
        self.zones_s = [((a - self.now).total_seconds(), (b - self.now).total_seconds(), n)
                        for a, b, n in all_zones if b > self.now]
        self.zone_starts = [z[0] for z in self.zones_s]
        # Abwesenheiten/Zonen im Fenster des laufenden Drucks (liegt vor `now`, deshalb eigene Listen)
        run0 = -self.running_s
        self.run_win_s = [((a - self.now).total_seconds(), (b - self.now).total_seconds())
                          for a, b, _ in self.windows if (b - self.now).total_seconds() > run0]
        self.run_zones_s = [((a - self.now).total_seconds(), (b - self.now).total_seconds())
                            for a, b, _ in all_zones if (b - self.now).total_seconds() > run0]
        # Davor liegt nichts Bekanntes (Abwesenheiten werden ab dem Vortag berechnet)
        self.run_known_s = (datetime.combine(self.now.date() - timedelta(days=1), time()) - self.now).total_seconds()
        if config.mode == 'nacht':
            self.time_weight = 1.0 / max(60, int(config.change_value_s or 3600))
        else:
            self.time_weight = TIME_TIEBREAK_PER_S
        # Fixierte Positionen: {position: item-index}; optimiert wird nur über self.free
        n = len(items)
        self.pinned = {}
        for p, i in sorted((it.pin, i) for i, it in enumerate(items) if it.pin is not None):
            p = min(max(int(p), 0), n - 1)
            free_pos = [q for q in range(n) if q not in self.pinned]
            p = min(free_pos, key=lambda q: (abs(q - p), q))
            self.pinned[p] = i
        pinned_idx = set(self.pinned.values())
        self.free = [i for i in range(n) if i not in pinned_idx]
        # Düsen als kleine Zustandsnummern (0 = unbekannt bzw. Plate ohne Angabe) mit vorab berechneten
        # Übergängen: nz_chg[eingebaut][plate] = Wechsel nötig, nz_next[eingebaut][plate] = danach eingebaut
        self.nz_keys = [None]
        self.item_nz = [self._nz_state(it.nozzle) for it in items]
        self.nz0 = self._nz_state(config.nozzle)
        self.nz_chg, self.nz_next = [], []
        for cur, kc in enumerate(self.nz_keys):
            chg, nxt = [], []
            for want, kw in enumerate(self.nz_keys):
                if want == 0:                       # Plate ohne Angabe: passt, eingebaute Düse bleibt
                    chg.append(0), nxt.append(cur)
                elif cur == 0:                      # eingebaute Düse unbekannt: passt, ab jetzt gilt die der Plate
                    chg.append(0), nxt.append(want)
                elif compatible(kc, kw):            # Flussart offen: passt – und legt sich auf die genaue fest
                    chg.append(0), nxt.append(want if kc[1] is None and kw[1] is not None else cur)
                else:
                    chg.append(1), nxt.append(want)
            self.nz_chg.append(chg)
            self.nz_next.append(nxt)
        self.nz_any = any(self.item_nz)
        self.nz_w = max(0.0, float(config.nozzle_weight or 0.0))
        self.nz_time = max(0, int(config.nozzle_change_s or 0))
        # Ohne Gewicht und ohne Zeit ändert die Düse nichts an den Kosten (nur an der Anzeige) – dann bleibt
        # die Bewertung exakt wie ohne Düsen
        self.nz_cost = self.nz_any and (self.nz_w > 0 or self.nz_time > 0)
        # Kosten-Cache nach Klassenfolge: Kopien derselben Plate (gleiche Spulen, Dauer, Priorität, Gramm, Düse)
        # sind austauschbar – ihre Vertauschung ist dieselbe Reihenfolge und kostet keine neue Bewertung
        classes = {}
        self.cls = []
        for i, it in enumerate(items):
            key = (self.needs[i], self.durations[i], self.prio[i],
                   tuple(sorted((k, round(float(v or 0), 3)) for k, v in (it.grams or {}).items())),
                   tuple(sorted(it.external or [])), self.item_nz[i] if self.nz_cost else 0)
            self.cls.append(classes.setdefault(key, len(classes)))
        self._cost_cache = {}

    def _nz_state(self, nozzle):
        """Zustandsnummer einer Düse (0 = keine Angabe); neue Schlüssel werden angelegt."""
        key = as_key(nozzle)
        if key is None:
            return 0
        if key not in self.nz_keys:
            self.nz_keys.append(key)
        return self.nz_keys.index(key)

    def nozzle_track(self, order):
        """Düse entlang der Reihenfolge: je Position (Wechsel 0/1, Zustand davor, Zustand danach) –
        Zustandsnummern, self.nz_keys[n] ist der Schlüssel (0 = unbekannt)."""
        chg, nxt, inz = self.nz_chg, self.nz_next, self.item_nz
        cur = self.nz0
        out = []
        for idx in order:
            w = inz[idx]
            out.append((chg[cur][w], cur, nxt[cur][w]))
            cur = nxt[cur][w]
        return out

    def expand(self, free_order):
        """Reihenfolge der freien Plates → vollständige Reihenfolge mit den fixierten."""
        if not self.pinned:
            return list(free_order)
        it = iter(free_order)
        return [self.pinned[pos] if pos in self.pinned else next(it)
                for pos in range(len(self.items))]

    def replacement_for(self, key, needed_g):
        """Ersatzspule je Spule – einmal gesucht, dann für alle Bewertungen und den Plan gleich."""
        if key not in self._repl_cache:
            self._repl_cache[key] = self._repl_raw(key, needed_g) if self._repl_raw else None
        return self._repl_cache[key]

    def cost(self, free_order):
        full = self.expand(free_order)
        key = tuple(self.cls[i] for i in full)
        c = self._cost_cache.get(key)
        if c is None:
            if self.refill:
                rf = refill_plan(full, self.items, self.resources, self.replacement_for, self.buffer_for,
                                 initial=self.initial)
                c = self.simulate(full, substitutions=rf['substitutions'] or None, retire=rf['retire'],
                                  additions=rf['additions'] or None)
            else:
                c = self.simulate(full)
            self._cost_cache[key] = c
        return c

    def evaluate(self, full):
        """Kosten, Einlagen, Ende (datetime) und Düsenwechsel einer vollständigen Reihenfolge, mit
        Nachfüllspulen – für Vergleiche in den Begründungen ("was wäre, wenn …")."""
        kw = {}
        if self.refill:
            rf = refill_plan(full, self.items, self.resources, self.replacement_for, self.buffer_for,
                             initial=self.initial)
            kw = {'substitutions': rf['substitutions'] or None, 'retire': rf['retire'],
                  'additions': rf['additions'] or None}
        sim = self.simulate(full, record=True, **kw)
        end = sim['timeline'][-1][1] if sim['timeline'] else self.now
        return sim['cost'], sim['insertions'], end, sim['nozzle_changes']

    def can_change_now(self, old, new):
        """Lässt sich der Tausch old → new schon während des laufenden Drucks machen? Der Slot darf vom
        laufenden Druck nicht gebraucht werden, die neue Spule nicht schon drin liegen, und im Fenster muss
        jemand da sein, ohne dass eine "keine Wechsel"-Zone gilt."""
        if not self.running_s or old in self.running_block or new in self.initial:
            return False
        a, b = max(-self.running_s, self.run_known_s), 0.0
        if b <= a:
            return False
        cands = [a] + [e for s, e in self.run_win_s if a < e < b] + [e for s, e in self.run_zones_s if a < e < b]
        for t in cands:
            if not any(s <= t < e for s, e in self.run_win_s) and not any(s <= t + 0.5 and t < e for s, e in self.run_zones_s):
                return True
        return False

    def simulate(self, order, substitutions=None, record=False, retire=(), additions=None, hints=None):
        """Kosten einer Reihenfolge (KTNS). Mit record=True zusätzlich die Schrittdetails.

        substitutions: {(position, alte_ressource): neue_ressource} für Ersatzspulen.
        additions:     {position: {ressource}} zusätzlich im AMS (Nachfüllspule).
        hints:         je Position die Slot-Belegung eines früher berechneten Plans (oder None) – kommt
                       eine Spule rein, geht sie möglichst in denselben Slot wie damals (eingefrorener Plan).
        """
        self.evals += 1
        all_needs = self.needs
        if substitutions or additions:
            needs = []
            for pos, idx in enumerate(order):
                need = {(substitutions or {}).get((pos, r), r) for r in all_needs[idx]}
                for r in sorted((additions or {}).get(pos, ())):
                    if len(need) >= SLOTS and r not in need:
                        break           # Sicherheitsnetz: refill_plan prüft die Slots schon
                    need.add(r)
                needs.append(tuple(sorted(need)))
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

        # Düsenwechsel je Position (hängen nur von der Reihenfolge ab) und ihre Zeit vor dem Start.
        # nzc/extra bleiben None, wenn in dieser Reihenfolge keiner anfällt bzw. er keine Zeit kostet.
        nzc = extra = None
        n_nz = 0
        if self.nz_cost or (record and self.nz_any):
            chg_t, nxt_t, inz = self.nz_chg, self.nz_next, self.item_nz
            cur_nz = self.nz0
            nzc = []
            for idx in order:
                w = inz[idx]
                c = chg_t[cur_nz][w]
                nzc.append(c)
                n_nz += c
                cur_nz = nxt_t[cur_nz][w]
            if not n_nz:
                nzc = None
            elif self.nz_time:
                nzt = self.nz_time
                extra = [nzt * c for c in nzc]

        slots = list(self.initial)
        insertions = 0
        swaps = 0
        steps = [] if record else None
        ins_counts = []
        zones = self.zones_s
        before = [] if zones else None      # AMS vor jedem Schritt
        ins_det = [] if zones else None     # [(slot, alt, neu)] je Schritt
        cost = 0.0
        n_normal = 0            # nicht dringende Plates bisher – jedes davor zählt für ein dringendes als Verstoß
        urgent, high, low, lowest = self.urgent, self.high, self.low, self.lowest
        n_lowest = 0            # "niedrigst" bisher – jedes zählt für ein anderes Plate dahinter als Verstoß
        last = len(order) - 1
        inf = float('inf')
        if zones:
            # Zeitachse ohne Vorziehen mitführen (wie in _avoid_zone_changes), um Wechsel in einer
            # "keine Wechsel"-Zone schon bei der Wahl der Spule zu erkennen
            change_s = self.config.change_s
            durations = self.durations
            t_end = 0.0
            starts = []
            ktns_timeline = []
        for pos, idx in enumerate(order):
            need = needs[pos]
            # Harte Regeln als Anzahl der Verstöße (Inversionen), nicht als Konstante: Steht vorne ein
            # fixiertes normales Plate, zieht es ein dringendes sonst nirgends mehr nach vorne
            if urgent[idx]:
                cost += URGENT_VIOLATION * n_normal
            else:
                n_normal += 1
            if high[idx]:
                cost += HIGH_POSITION_WEIGHT * pos
            elif low[idx]:
                cost += LOW_POSITION_WEIGHT * (last - pos)
            # "niedrigst" hart am Ende: nichts anderes danach
            if lowest[idx]:
                n_lowest += 1
            else:
                cost += URGENT_VIOLATION * n_lowest
            actions = [] if record else None
            n_in = 0
            prev_need = needs[pos - 1] if pos else ()
            movable = None
            if zones:
                before.append(list(slots))
                det = []
                ins_det.append(det)
                missing = sum(1 for r in need if r not in slots)
                if missing > slots.count(None):
                    ch = change_s * missing + (extra[pos] if extra else 0)
                    s0 = self.ready_start(t_end, ch) - max(1, ch)
                    if self._zone_at(s0) is not None:
                        movable = lambda cur, r: self._movable(cur, r, pos, needs, before, starts, ins_counts, extra)  # noqa: E731
            hint = hints[pos] if hints and pos < len(hints) else None
            for r in need:
                if r in slots:
                    continue
                # Eingefrorener Plan: derselbe Slot wie bei der Berechnung, sofern er jetzt nicht gebraucht wird
                held = hint.index(r) if hint and r in hint and hint.index(r) < SLOTS else None
                if held is not None and slots[held] is not None and slots[held] in need:
                    held = None
                if held is not None and slots[held] is not None:
                    cur = slots[held]
                    lst = positions.get(cur)
                    k = bisect_right(lst, pos) if lst else 0
                    target, best_nu = held, (lst[k] if lst and k < len(lst) else None)
                    if record:
                        actions.append({'type': 'out', 'slot': target, 'res': cur, 'next_use': best_nu})
                    swaps += 1
                elif held is not None:
                    target = held
                elif None in slots:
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
                        # dann eine Spule, die der vorige Schritt nicht nutzt (so lässt sich der
                        # Wechsel bei Bedarf vorziehen, z. B. auf den Abend vor der Arbeit)
                        key = (-far, tie, cur in prev_need, sl)
                        # Wechsel fiele z. B. auf morgens vor der Arbeit: lieber eine Spule raus, deren
                        # Wechsel sich vorziehen lässt (auch wenn sie später nochmal rein muss), statt
                        # eine, die bis eben noch gedruckt hat – sonst blockieren lange nicht gebrauchte
                        # Spulen den Slot und der Wechsel landet doch vor der Arbeit
                        if movable is not None:
                            key = (not movable(cur, r),) + key
                        if best_key is None or key < best_key:
                            best_key, target, best_nu = key, sl, nu
                    if record:
                        actions.append({'type': 'out', 'slot': target, 'res': slots[target],
                                        'next_use': best_nu})
                    swaps += 1
                if zones:
                    det.append((target, slots[target], r))
                slots[target] = r
                insertions += 1
                n_in += 1
                if record:
                    actions.append({'type': 'in', 'slot': target, 'res': r})
            ins_counts.append(n_in)
            if zones:
                start = self.ready_start(t_end, change_s * n_in + (extra[pos] if extra else 0))
                t_end = start + durations[idx]
                starts.append(start)
                ktns_timeline.append((start, t_end))
            if record:
                steps.append({'pos': pos, 'idx': idx, 'need': need, 'actions': actions,
                              'ams_after': list(slots)})
        cost += insertions
        if n_nz:
            cost += self.nz_w * n_nz

        moves = []
        timeline = None
        if zones:
            moves, penalty, ins_counts, timeline = self._avoid_zone_changes(
                needs, before, ins_det, ins_counts, order, ktns_timeline, nzc, extra)
            cost += penalty
        if timeline is None and (self.win_s or record):
            timeline, _ = self._timeline(order, ins_counts, extra)
        if timeline is not None:
            makespan = timeline[-1][1] if timeline else 0.0
        else:
            # Ohne Abwesenheiten ist die Zeitachse lückenlos
            makespan = sum(self.durations[i] for i in order) + self.config.change_s * insertions
            if extra:
                makespan += self.nz_time * n_nz
        cost += self.time_weight * makespan
        if not record:
            return cost
        # Vorgezogene Wechsel in die Schrittdetails übernehmen (t = -1: schon während des laufenden Drucks)
        now_actions = []
        for k, t, slot in moves:
            moved = [a for a in steps[k]['actions'] if a['slot'] == slot]
            steps[k]['actions'] = [a for a in steps[k]['actions'] if a['slot'] != slot]
            for a in moved:
                a['moved_from'] = k
            if t < 0:
                for a in moved:
                    a['now'] = True
                now_actions.extend(moved)
            else:
                steps[t]['actions'].extend(moved)
            new = next(a['res'] for a in moved if a['type'] == 'in')
            for t2 in range(max(t, 0), k):
                steps[t2]['ams_after'][slot] = new
        base = self.now
        return {'cost': cost, 'insertions': insertions, 'swaps': swaps, 'steps': steps, 'now_actions': now_actions,
                'nozzle_changes': n_nz,
                'timeline': [(base + timedelta(seconds=a), base + timedelta(seconds=b)) for a, b in timeline]}

    def _zone_at(self, t):
        """Index der "keine Wechsel"-Zone, in der t liegt, sonst None.

        Mit etwas Toleranz am Anfang: Ein Wechsel, der genau mit dem Ende einer Abwesenheit beginnt (= Zonenstart),
        liegt in der Zone – Gleitkomma-Rundung darf das nicht kippen."""
        k = bisect_right(self.zone_starts, t + 0.5) - 1
        if k >= 0 and self.zones_s[k][1] > t:
            return k
        return None

    def _movable(self, cur, r, pos, needs, before, starts, ins_counts, extra):
        """Lässt sich der Tausch cur → r an Schritt pos auf einen früheren Schritt außerhalb einer
        "keine Wechsel"-Zone vorziehen? (Gleiche Regel wie in _avoid_zone_changes.)
        extra: Zeit des Düsenwechsels je Schritt (oder None)."""
        change_s = self.config.change_s
        for t in range(pos - 1, -1, -1):
            if (cur is not None and cur in needs[t]) or r in before[t]:
                return False
            if self._zone_at(starts[t] - max(1, change_s * (ins_counts[t] + 1) + (extra[t] if extra else 0))) is None:
                return True
        # Noch vor Schritt 1: während des laufenden Drucks
        return self.can_change_now(cur, r)

    def _avoid_zone_changes(self, needs, before, ins_det, ins_counts, order, timeline, nzc, extra):
        """Wechsel, die in eine "keine Wechsel"-Zone fallen, auf einen früheren Schritt vorziehen
        (die Spule kommt dann schon z. B. am Vorabend rein). Was sich nicht vorziehen lässt, kostet
        NOCHANGE_PENALTY je Einlage. timeline: Zeitachse zu ins_counts (aus simulate).
        nzc/extra: Düsenwechsel je Schritt (0/1) und seine Zeit (oder None) – er bleibt immer an seinem
        Schritt und kostet in der Zone NOCHANGE_PENALTY × nozzle_weight.
        Rückgabe: Verschiebungen [(k, t, slot)], Strafkosten, Einlagen je Schritt, Zeitachse danach."""
        ins_counts = list(ins_counts)
        moves = []
        change_s = self.config.change_s

        def change_in_zone(k, n):
            # Gewechselt wird direkt vor dem Start (Wechselzeit), nicht erst beim Start
            return self._zone_at(timeline[k][0] - max(1, change_s * n + (extra[k] if extra else 0))) is not None

        for k in range(len(order)):
            if not ins_det[k] or not change_in_zone(k, ins_counts[k]):
                continue
            for slot, old, new in ins_det[k]:
                t = k - 1
                target = None
                while t >= 0:
                    if (old is not None and old in needs[t]) or new in before[t]:
                        break
                    if not change_in_zone(t, ins_counts[t] + 1):
                        target = t
                        break
                    t -= 1
                if target is None and t < 0 and self.can_change_now(old, new):
                    target = -1          # schon während des laufenden Drucks (kostet keine Wechselzeit)
                if target is None:
                    continue
                moves.append((k, target, slot))
                ins_counts[k] -= 1
                if target >= 0:
                    ins_counts[target] += 1
                for t2 in range(target + 1, k + 1):
                    before[t2][slot] = new
        penalty = 0.0
        if moves:
            timeline, _ = self._timeline(order, ins_counts, extra)
        for k in range(len(order)):
            if ins_counts[k] and change_in_zone(k, ins_counts[k]):
                penalty += NOCHANGE_PENALTY * ins_counts[k]
        if nzc and self.nz_w:
            for k in range(len(order)):
                if nzc[k] and change_in_zone(k, ins_counts[k]):
                    penalty += NOCHANGE_PENALTY * self.nz_w
        return moves, penalty, ins_counts, timeline

    def _window_at(self, t):
        """Index der Abwesenheit, in der t liegt (beginn ≤ t < ende), sonst None."""
        k = bisect_right(self.win_starts, t) - 1
        if k >= 0 and self.win_s[k][1] > t:
            return k
        return None

    def ready_start(self, ready, change):
        """Frühester Druckstart: jemand ist da, und die Wechsel sind vor der nächsten Abwesenheit erledigt."""
        windows = self.win_s
        s = ready
        while True:
            k = self._window_at(s)
            if k is not None:
                s = windows[k][1]
                continue
            if change > 0:
                k = bisect_right(self.win_starts, s)
                if k < len(windows) and windows[k][0] < s + change:
                    s = windows[k][1]
                    continue
            return s + change

    def _timeline(self, order, ins_counts, extra, detail=False):
        """Start/Ende je Schritt in Sekunden ab jetzt, mit Warten auf das Ende von Abwesenheiten.
        extra: Zeit des Düsenwechsels je Schritt (oder None) – zählt zur Wechselzeit vor dem Start.

        Rückgabe: [(start, ende)], mit detail=True zusätzlich je Schritt
        {'idle': s, 'wait_name': str|None, 'through': [Namen]}, sonst None."""
        change_s = self.config.change_s
        durations = self.durations
        windows = self.win_s
        t = 0.0
        out = []
        info = [] if detail else None
        for pos, idx in enumerate(order):
            change = change_s * ins_counts[pos]
            if extra:
                change += extra[pos]
            start = self.ready_start(t, change) if windows else t + change
            end = start + durations[idx]
            out.append((start, end))
            if detail:
                idle = start - change - t
                wait = self._window_at(t) if idle > 0 else None
                k = bisect_right(self.win_starts, end)
                through = [self.win_names[j] for j in range(max(0, k - 8), k)
                           if windows[j][0] < end and windows[j][1] > start]
                info.append({'idle': idle, 'wait_name': self.win_names[wait] if wait is not None else None,
                             'through': through})
            t = end
        return out, info


def _greedy(problem, first=None):
    """Greedy: nächste Plate mit den wenigsten fehlenden Spulen bzw. größter Überschneidung.
    Ein Düsenwechsel zählt wie `nozzle_weight` fehlende Spulen."""
    remaining = list(problem.free)
    order = []
    loaded = [s for s in problem.initial if s is not None]
    recent = {r: i for i, r in enumerate(loaded)}
    tick = len(loaded)
    nz = problem.nz_cost
    nz_chg, nz_next, inz, nzw = problem.nz_chg, problem.nz_next, problem.item_nz, problem.nz_w
    cur_nz = problem.nz0
    if first is not None:
        remaining.remove(first)
        order.append(first)
        cur_nz = nz_next[cur_nz][inz[first]]
        for r in problem.needs[first]:
            if r not in loaded:
                loaded.append(r)
            recent[r] = tick
            tick += 1
    while remaining:
        urgent_left = [i for i in remaining if problem.urgent[i]]
        not_lowest = [i for i in remaining if not problem.lowest[i]]
        pool = urgent_left or not_lowest or remaining
        best = None
        for i in pool:
            need = problem.needs[i]
            missing = sum(1 for r in need if r not in loaded)
            overlap = len(need) - missing
            # Plates, deren Spulen auch andere offene Plates brauchen, eher früh
            key = (missing + nzw if nz and nz_chg[cur_nz][inz[i]] else missing, -overlap,
                   0 if problem.high[i] else (2 if problem.low[i] else 1), i)
            if best is None or key < best[0]:
                best = (key, i)
        i = best[1]
        remaining.remove(i)
        order.append(i)
        cur_nz = nz_next[cur_nz][inz[i]]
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


def _greedy_time(problem, noise=None):
    """Zeitbewusster Start (Modus "nacht"): Zeitachse mitführen und je Position die Plate wählen, die die Lücke
    bis zur nächsten Abwesenheit füllt oder sie mit wenig Leerlauf überbrückt – fehlende Spulen zählen wie
    Wechsel, ein Düsenwechsel mit Gewicht und Zeit, Leerlauf wie in den Kosten.
    noise(i) → Zufallsanteil für Varianten (fester Seed)."""
    remaining = list(problem.free)
    order = []
    loaded = [s for s in problem.initial if s is not None]
    recent = {r: i for i, r in enumerate(loaded)}
    tick = len(loaded)
    t = 0.0
    change_s = problem.config.change_s
    tw = problem.time_weight
    durations = problem.durations
    nz = problem.nz_cost
    nz_chg, nz_next, inz = problem.nz_chg, problem.nz_next, problem.item_nz
    nzw, nzt = problem.nz_w, problem.nz_time
    cur_nz = problem.nz0

    def advance(i):
        nonlocal t, tick, cur_nz
        need = problem.needs[i]
        missing = sum(1 for r in need if r not in loaded)
        change = change_s * missing
        if nz and nz_chg[cur_nz][inz[i]]:
            change += nzt
        cur_nz = nz_next[cur_nz][inz[i]]
        t = problem.ready_start(t, change) + durations[i]
        for r in need:
            if r not in loaded:
                if len(loaded) >= SLOTS:
                    cand = [x for x in loaded if x not in need]
                    loaded.remove(min(cand, key=lambda x: recent.get(x, -1)))
                loaded.append(r)
            recent[r] = tick
            tick += 1

    for pos in range(len(problem.items)):
        if pos in problem.pinned:
            advance(problem.pinned[pos])
            continue
        urgent_left = [i for i in remaining if problem.urgent[i]]
        not_lowest = [i for i in remaining if not problem.lowest[i]]
        pool = urgent_left or not_lowest or remaining
        best = None
        for i in pool:
            need = problem.needs[i]
            missing = sum(1 for r in need if r not in loaded)
            change = change_s * missing
            nz_change = nz and nz_chg[cur_nz][inz[i]]
            if nz_change:
                change += nzt
            start = problem.ready_start(t, change)
            end = start + durations[i]
            idle = start - change - t
            k = problem._window_at(end)
            if k is not None and len(remaining) > 1:
                idle += problem.win_s[k][1] - end            # Drucker steht bis zum Ende der Abwesenheit
            score = missing + tw * idle + (noise(i) if noise else 0.0)
            if nz_change:
                score += nzw
            key = (round(score, 6), 0 if problem.high[i] else (2 if problem.low[i] else 1), -durations[i], i)
            if best is None or key < best[0]:
                best = (key, i)
        i = best[1]
        remaining.remove(i)
        order.append(i)
        advance(i)
    return order


def _local_search(problem, order, budget):
    """Insert-, Swap-, 2-opt- und Or-opt-Nachbarschaften, first improvement (nur freie Plates)."""
    best_cost = problem.cost(order)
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
                c = problem.cost(cand)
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
                    c = problem.cost(cand)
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
                c = problem.cost(cand)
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
                c = problem.cost(cand)
                if c < best_cost - 1e-9:
                    order, best_cost, improved = cand, c, True
                    break
            if improved:
                break
    return order, best_cost


def optimize(problem, base_order=None):
    """Beste gefundene Reihenfolge (Liste von Item-Indizes, inkl. fixierter) und Kosten."""
    n = len(problem.free)
    if len(problem.items) == 0:
        return [], 0.0
    if n == 0:
        full = problem.expand([])
        return full, problem.simulate(full)
    budget = problem.config.eval_budget or max(2000, EVAL_WORK // max(n, 8))
    starts = []
    # Die gespeicherte Reihenfolge zuerst: bei gleichen Kosten bleibt der Plan stabil
    # (neue Plates werden "angehängt" statt alles umzuwerfen).
    free_set = set(problem.free)
    base = None
    if base_order is not None:
        base = [i for i in base_order if i in free_set]
        if len(base) != n:
            base = None
        else:
            starts.append(base)
    starts.append(_greedy(problem))
    # Zeitbewusste Starts (Modus "nacht" mit Abwesenheiten): einer ohne, bei überschaubaren Plänen zwei mit
    # festem Zufallsanteil (große Pläne: Laufzeit)
    time_start = None
    if problem.config.mode == 'nacht' and problem.win_s:
        time_start = _greedy_time(problem)
        starts.append(time_start)
        for v in range(2 if n <= 30 else 0):
            rnd_v = random.Random(100 + v)
            starts.append(_greedy_time(problem, noise=lambda i, r=rnd_v: r.random() * 0.8))
    # Mehrere Greedy-Starts (jede Plate einmal vorne), begrenzt für große Pläne
    first_candidates = list(problem.free) if n <= 30 else []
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
        scored.append((problem.cost(s), len(scored), s))
    base_cost = scored[0][0] if base is not None else None
    scored.sort(key=lambda t: (t[0], t[1]))
    best_order, best_cost = scored[0][2], scored[0][0]
    # Lokale Suche auf den besten Startlösungen; das Budget wird aufgeteilt. Die gespeicherte Reihenfolge
    # bekommt die Hälfte: Ist sie auskonvergiert, "kriecht" der Plan bei späteren Aufrufen nicht weiter.
    # Der zeitbewusste Start ist immer dabei – als Startlösung oft schlechter, nach der lokalen Suche
    # bei großen Plänen aber häufig die beste.
    tops = scored[:4]
    for must in (base, time_start):
        if must is not None and not any(s == must for _, _, s in tops):
            tops = tops[:-1] + [next(t for t in scored if t[2] == must)]
    for cost, _, s in sorted(tops, key=lambda t: t[2] != base):
        rest = budget - problem.evals
        share = max(1, rest // 2 if s == base else rest // max(1, len(tops) - 1))
        o, c = _local_search(problem, list(s), min(budget, problem.evals + share))
        if c < best_cost - 1e-9:
            best_order, best_cost = o, c
    # Restbudget: Iterated Local Search – Teilstück verschieben ("Kick"), erneut lokal suchen.
    # Hilft vor allem mit Abwesenheiten, wo die Kosten sprunghaft sind. Fester Seed → deterministisch.
    rnd = random.Random(n)
    stale = 0
    while n >= 3 and problem.evals < budget and stale < 30:
        cand = list(best_order)
        i, j = sorted(rnd.sample(range(n + 1), 2))
        block = cand[i:j]
        rest = cand[:i] + cand[j:]
        k = rnd.randrange(len(rest) + 1)
        cand = rest[:k] + (block[::-1] if rnd.random() < 0.3 else block) + rest[k:]
        o, c = _local_search(problem, cand, budget)
        if c < best_cost - 1e-9:
            best_order, best_cost, stale = o, c, 0
        else:
            stale += 1
    # Bei großen Plänen ist das Budget vor dem lokalen Optimum erschöpft – spätere Aufrufe können dann noch
    # eine klar bessere Reihenfolge finden (plan()['search_exhausted'])
    problem.exhausted = problem.evals >= budget
    # Hysterese: Die gespeicherte Reihenfolge bleibt, wenn die beste gefundene nicht deutlich besser ist.
    # Sonst kippt der Plan bei jedem Aufruf, weil die Gesamtdauer jeder Reihenfolge mit der Uhrzeit wandert.
    if base is not None and best_cost > base_cost - (problem.config.stability_margin or 0.0):
        return problem.expand(base), base_cost
    return problem.expand(best_order), best_cost


def brute_force(problem):
    """Exaktes Optimum durch Ausprobieren aller Reihenfolgen (nur für kleine Tests)."""
    best = None
    for perm in itertools.permutations(problem.free):
        c = problem.cost(list(perm))
        if best is None or c < best[0] - 1e-9:
            best = (c, list(perm))
    return problem.expand(best[1]), best[0]


# ── Nachfüll- und Ersatzspulen ───────────────────────────────────────────

def refill_plan(order, items, resources, replacement_for=None, buffer_for=None, step_offset=0, initial=None):
    """Nachfüll- und Ersatzspulen entlang der Reihenfolge (Vorwärtsdurchlauf über die Positionen).

    Je Position werden die Gramm aller Spulen vom Rest abgezogen. Reicht eine Spule nicht mehr (oder wird sie mit
    Puffer knapp), kommt die Nachfüllspule dazu ins AMS (Join: die alte wird im selben Druck aufgebraucht, danach
    nur noch die neue) oder sie wird vor dem Druck getauscht (kein Slot frei für beide, externe Spule, oder unter
    MIN_LEFTOVER_G Rest und die alte läge nicht ohnehin schon im AMS). Als „schon im AMS“ gilt eine Spule, die
    im Druck davor gebraucht wurde bzw. vor dem ersten Druck in `initial` liegt. Ersatzspulen werden selbst
    weiterverfolgt – auch wenn andere Plates sie brauchen oder sie ihrerseits leer werden (Kette). Die
    Slot-Prüfung zählt die tatsächliche Belegung des Schritts nach allen bis dahin entschiedenen Ersetzungen.

    Rückgabe: pos_grams (je Position {Spule: g} nach Ersetzungen), substitutions {(pos, alt): neu},
    additions {pos: {neu}}, retire, joined {neu: (alt, pos, sicher leer)}, warnings, res_info (ergänzt)."""
    off = step_offset or 0
    res_info = dict(resources)
    n = len(order)
    pos_grams, substitutions, additions, joined, warnings = [], {}, {}, {}, []
    retire = set()
    cum = {}            # verbrauchte Gramm je Spule
    repl_of = {}        # Spule → Nachfüllspule (None = keine gefunden)
    warn_of = {}        # Spule → Warnung (wird fortgeschrieben)
    switched = {}       # alte Spule → (neue Spule, ab Position)
    done = set()        # ersetzte Spulen
    depth = {}          # Spule → Länge der Ersatzkette bis hierher (Ersatz des Ersatzes …), begrenzt

    def resolve(key, pos):
        seen = set()
        while key in switched and switched[key][1] <= pos and key not in seen:
            seen.add(key)
            key = switched[key][0]
        return key

    def info_of(key):
        return res_info.get(key) or {}

    loaded = {k for k in initial or () if k is not None}    # liegt vor dem Druck sicher im AMS
    for pos, idx in enumerate(order):
        if pos:
            loaded = set(pos_grams[-1])
        it = items[idx]
        here = {}                                   # Gramm je (aktueller) Spule in diesem Druck
        for r, g in it.grams.items():
            k = resolve(r, pos)
            here[k] = here.get(k, 0.0) + g
        for r in list(it.resources) + list(it.external):
            here.setdefault(resolve(r, pos), 0.0)
        ext_keys = {resolve(r, pos) for r in it.external}
        taken = {}                                  # davon schon verbucht (bei Ketten mehrfach besucht)
        queue = sorted(k for k in here if here[k] > 0)
        while queue:
            key = queue.pop(0)
            g = here.get(key, 0.0) - taken.get(key, 0.0)
            if g <= 1e-9:
                continue
            taken[key] = here.get(key, 0.0)
            if key in done:
                # Schon ersetzt (Join in diesem Druck): weitere Gramm hier gehen auf die Nachfüllspule
                nk = switched[key][0]
                here[key] -= g
                here[nk] = here.get(nk, 0.0) + g
                queue.append(nk)
                continue
            rem = info_of(key).get('remaining')
            if rem is None:
                continue
            c = cum.get(key, 0.0)
            short = c + g > rem + 1e-6
            buffer = max(0.0, float(buffer_for(key) or 0.0)) if buffer_for else 0.0
            if not short and c + g <= rem - buffer + 1e-6:
                cum[key] = c + g
                continue
            left = max(0.0, rem - c)
            label = info_of(key).get('label', key)
            is_ext = key in ext_keys or bool(info_of(key).get('external'))
            if key not in repl_of:
                needed = g + sum(gg for p2 in range(pos + 1, n) for r, gg in items[order[p2]].grams.items()
                                 if resolve(r, p2) == key)
                repl = None
                if replacement_for and depth.get(key, 0) < MAX_REFILL_CHAIN:
                    repl = replacement_for(key, max(0.0, needed - left))
                if repl and repl[0] != key:
                    repl_of[key] = repl[0]
                    res_info.setdefault(repl[0], repl[1])
                    depth[repl[0]] = max(depth.get(repl[0], 0), depth.get(key, 0) + 1)
                else:
                    repl_of[key] = None
            # Die Nachfüllspule kann selbst schon ersetzt sein (sie wurde vorher leer) → ihre Nachfolgerin nehmen.
            # Ist auch die schon aufgebraucht (Ersatzkette dreht sich im Kreis), gibt es keinen Ersatz.
            new_key = resolve(repl_of[key], pos) if repl_of[key] is not None else None
            if new_key == key or new_key in done:
                new_key = None
            if new_key is None:
                if short and key not in warn_of:
                    needed = g + sum(gg for p2 in range(pos + 1, n) for r, gg in items[order[p2]].grams.items()
                                     if resolve(r, p2) == key)
                    reach = (f'reicht nicht für Schritt {1 + off}' if pos == 0
                             else f'reicht nur bis Schritt {pos + off}')
                    warn_of[key] = {'type': 'spule_reicht_nicht', 'resource': key, 'step': pos + 1 + off,
                                    'replacement': None, 'joined': False,
                                    'text': f'{label} {reach} (es fehlen ca. {needed - left:.0f} g) '
                                            f'– keine Nachfüllspule gefunden'}
                    warnings.append(warn_of[key])
                cum[key] = c + g
                continue
            new_label = info_of(new_key).get('label', new_key)
            ams_keys = {resolve(r, pos) for r in it.resources}
            slots_needed = ams_keys | additions.get(pos, set()) | {new_key}
            # Fast leer: nur dazulegen, wenn die alte ohnehin drin liegt – sie wird leer gedruckt, das AMS
            # wechselt dann selbst. Müsste sie erst eingelegt werden, lohnt das nicht.
            join = ((left >= MIN_LEFTOVER_G or (short and key in loaded))
                    and len(slots_needed) <= SLOTS and not is_ext)
            warn = warn_of.get(key)
            if join:
                retire.add(key)
                additions.setdefault(pos, set()).add(new_key)
                use = min(g, left)
                here[key] = here[key] - g + use
                taken[key] = here[key]
                if g - use > 1e-6:
                    here[new_key] = here.get(new_key, 0.0) + g - use
                    queue.append(new_key)
                if short or new_key not in joined:
                    joined[new_key] = (key, pos, short)
                if warn is not None and short:
                    warn['text'] += (f'; in Schritt {pos + 1 + off} wird sie aufgebraucht, '
                                     f'danach nur noch {new_label}')
                if warn is None:
                    if short and left < MIN_LEFTOVER_G:
                        text = (f'{label} ist laut Waage so gut wie leer (ca. {left:.0f} g) → bleibt in Schritt '
                                f'{pos + 1 + off} drin und wird leer gedruckt, {new_label} kommt als Nachfüllspule '
                                f'dazu ins AMS (füllt automatisch nach), danach nur noch {new_label}')
                    elif short:
                        text = (f'{label} reicht in Schritt {pos + 1 + off} nur noch für ca. {left:.0f} g → '
                                f'{new_label} kommt als Nachfüllspule dazu ins AMS (füllt automatisch nach), '
                                f'danach nur noch {new_label}')
                    else:
                        text = (f'{label} wird in Schritt {pos + 1 + off} knapp (ca. {left:.0f} g da, {g:.0f} g nötig, '
                                f'Puffer {buffer:.0f} g) → {new_label} kommt vorsorglich als Nachfüllspule dazu ins AMS '
                                f'(füllt automatisch nach, falls die Spule leer wird)')
                    warn_of[key] = {'type': 'spule_reicht_nicht' if short else 'spule_knapp', 'resource': key,
                                    'step': pos + 1 + off, 'replacement': new_key, 'joined': True, 'text': text}
                    warnings.append(warn_of[key])
                if not short:
                    # Alte Spule hat laut Waage noch Rest → im nächsten Druck ggf. wieder beide
                    cum[key] = c + g
                    continue
                cum[key] = rem
                switched[key] = (new_key, pos + 1)
                done.add(key)
            elif not short and left >= MIN_LEFTOVER_G:
                # Kein Slot frei für beide (bzw. externe Spule): alte Spule weiter nutzen, nur warnen
                if warn is None:
                    how = ('externe Spule, kein automatisches Nachfüllen' if is_ext
                           else f'kein Slot frei für {new_label} als Nachfüllspule')
                    warn_of[key] = {'type': 'spule_knapp', 'resource': key, 'step': pos + 1 + off,
                                    'replacement': new_key, 'joined': False,
                                    'text': f'{label} wird in Schritt {pos + 1 + off} knapp (ca. {left:.0f} g da, '
                                            f'{g:.0f} g nötig, Puffer {buffer:.0f} g) – {how}, ggf. vorher auf '
                                            f'{new_label} wechseln'}
                    warnings.append(warn_of[key])
                cum[key] = c + g
                continue
            elif here[key] - g > 1e-9:
                # Die Spule druckt in diesem Schritt schon (eigene Gramm) und bekommt über eine Ersatzkette weitere
                # dazu, ohne Slot für eine Nachfüllspule: Sie bleibt drin und wird überzogen (Hinweis), ab dem
                # nächsten Druck gilt die neue – ein Tausch "vor dem Druck" wäre hier unmöglich
                retire.add(key)
                missing = c + g - rem
                if warn is None:
                    warn_of[key] = {'type': 'spule_reicht_nicht', 'resource': key, 'step': pos + 1 + off,
                                    'replacement': new_key, 'joined': False,
                                    'text': f'{label} reicht in Schritt {pos + 1 + off} nicht (es fehlen ca. {missing:.0f} g, '
                                            f'kein Slot frei für {new_label} als Nachfüllspule) → danach auf {new_label} wechseln'}
                    warnings.append(warn_of[key])
                else:
                    warn['text'] += (f', in Schritt {pos + 1 + off} fehlen ca. {missing:.0f} g (kein Slot frei für '
                                     f'{new_label}), danach auf {new_label} wechseln')
                cum[key] = c + g
                switched[key] = (new_key, pos + 1)
                done.add(key)
            else:
                # Tausch vor dem Druck: ab hier nur noch die neue Spule, die Gramm dieses Drucks gehen auf sie
                retire.add(key)
                if warn is None:
                    reach = (f'reicht nicht für Schritt {1 + off}' if pos == 0
                             else f'reicht nur bis Schritt {pos + off}')
                    if is_ext:
                        why = ' (externe Spule, kein automatisches Nachfüllen)'
                    else:
                        why = ('' if left < MIN_LEFTOVER_G or not short
                               else ' (kein Slot frei, um beide Spulen gleichzeitig einzulegen)')
                    if not short:
                        reach = f'ist vor Schritt {pos + 1 + off} so gut wie leer'
                    warn_of[key] = {'type': 'spule_reicht_nicht', 'resource': key, 'step': pos + 1 + off,
                                    'replacement': new_key, 'joined': False,
                                    'text': f'{label} {reach} → vor Schritt {pos + 1 + off} {new_label} einlegen{why}'}
                    warnings.append(warn_of[key])
                else:
                    warn['text'] += f', vor Schritt {pos + 1 + off} ganz auf {new_label} wechseln'
                here[key] -= g
                here[new_key] = here.get(new_key, 0.0) + g
                switched[key] = (new_key, pos)
                done.add(key)
                if key in additions.get(pos, ()):
                    # Die Nachfüllspule, die hier dazukommen sollte, ist selbst schon leer → ihre Nachfolgerin dazu
                    additions[pos].discard(key)
                    additions[pos].add(new_key)
                    if key in joined:
                        joined[new_key] = joined.pop(key)
                queue.append(new_key)
        # Ersetzungen dieses Schritts festhalten; Spulen ohne Gramm, die ersetzt wurden, verschwinden aus der Liste
        for r in list(it.resources) + list(it.external):
            k = resolve(r, pos)
            if k != r:
                substitutions[(pos, r)] = k
                if abs(here.get(r, 0.0)) < 1e-9:
                    here.pop(r, None)
        pos_grams.append({k: round(g, 6) for k, g in here.items() if g > 1e-9 or k in additions.get(pos, ())
                          or k in {resolve(r, pos) for r in list(it.resources) + list(it.external)}})
    return {'pos_grams': pos_grams, 'substitutions': substitutions, 'additions': additions, 'retire': retire,
            'joined': joined, 'warnings': warnings, 'res_info': res_info}


# ── Öffentliche Schnittstelle ────────────────────────────────────────────

def plan(items, resources, initial_slots, config, base_order=None, replacement_for=None, buffer_for=None,
         slot_hints=None):
    """Plan berechnen.

    items:          [Item]
    resources:      {key: {'label', 'short', 'color', 'material', 'remaining', 'assigned'}}
    initial_slots:  4 Einträge: Ressourcen-Schlüssel, 'unknown:<n>' oder None (leer)
    replacement_for(key, needed_g) → (neuer_key, resource_info) | None
    slot_hints:     {item_id: [4 Slot-Ressourcen]} – AMS je Schritt aus einer früheren Berechnung; neue
                    Spulen kommen möglichst wieder in denselben Slot (eingefrorener Plan bleibt stabil)
    buffer_for(key) → Puffer in g (Wiegen ist ungenau): reicht der Rest nur knapp, kommt die
                      Nachfüllspule vorsorglich dazu ins AMS. 0/None = nur, wenn sie laut Waage nicht reicht.
    """
    config.now = config.now or datetime.now()
    plannable, unplannable, manual = [], [], []
    for it in items:
        it.nozzle = as_key(it.nozzle)
        distinct = sorted(set(it.resources))
        external = [r for r in distinct if (resources.get(r) or {}).get('external')]
        distinct = [r for r in distinct if r not in external]
        if external and it.pin is None:
            names = ', '.join(_res_text(resources, r) for r in external)
            manual.append({'item': it, 'reason': f'{names} muss als externe Spule eingelegt werden – '
                                                 f'wird nicht automatisch geplant, an einer Position fixieren'})
        elif len(distinct) > SLOTS:
            unplannable.append({'item': it, 'reason':
                                f'benötigt {len(distinct)} verschiedene Spulen – das AMS hat nur {SLOTS} Slots'})
        else:
            it.resources = distinct
            it.external = external
            plannable.append(it)

    problem = Problem(plannable, initial_slots, config, resources, replacement_for, buffer_for)
    base = None
    if base_order is not None:
        pos = {it.id: i for i, it in enumerate(plannable)}
        base = [pos[x] for x in base_order if x in pos]
        base += [i for i in range(len(plannable)) if i not in base]
    order, _ = optimize(problem, base)

    rf = refill_plan(order, plannable, resources, problem.replacement_for, buffer_for, config.step_offset or 0,
                     initial=problem.initial)
    pos_grams, substitutions, additions = rf['pos_grams'], rf['substitutions'], rf['additions']
    joined, warnings, retire, res_info = rf['joined'], rf['warnings'], rf['retire'], rf['res_info']

    hints = [slot_hints.get(plannable[idx].id) for idx in order] if slot_hints else None
    sim = problem.simulate(order, substitutions=substitutions or None, record=True, retire=retire,
                           additions=additions or None, hints=hints)
    replaced = {w['replacement']: w['resource'] for w in warnings if w.get('replacement')}
    steps = _describe(problem, plannable, order, sim, res_info, config, retire, replaced, joined, substitutions)
    nozzle_changes = sum(1 for st in steps if st['nozzle_change'])

    # Benötigte Spulen je Schritt (in AMS-Reihenfolge) mit Gramm
    for pos, st in enumerate(steps):
        used = pos_grams[pos]
        slot_of = {k: i for i, k in enumerate(st['ams_after']) if k is not None}
        st['filaments'] = [{'resource': k, 'grams': round(used.get(k, 0.0), 1), 'slot': slot_of.get(k),
                            'reserve': k in additions.get(pos, ()) and used.get(k, 0.0) < 0.05}
                           for k in sorted(st['need'], key=lambda k: (slot_of.get(k, SLOTS), str(k)))]
        st['filaments'] += [{'resource': k, 'grams': round(used.get(k, 0.0), 1), 'slot': None, 'external': True}
                            for k in st['external']]

    # Gramm pro Spule gegen den Rest
    grams = {}
    for pos in range(len(order)):
        for key, g in pos_grams[pos].items():
            grams[key] = grams.get(key, 0.0) + g
    # Vorsorglich eingeplante Nachfüllspulen (laut Waage 0 g) müssen trotzdem bereitliegen
    for new in joined:
        grams.setdefault(new, 0.0)
    gram_rows = []
    for key, g in sorted(grams.items(), key=lambda kv: res_info.get(kv[0], {}).get('label', kv[0])):
        info = res_info.get(key, {})
        rem = info.get('remaining')
        gram_rows.append({'resource': key, 'label': info.get('label', key), 'color': info.get('color'),
                          'needed': round(g, 1), 'remaining': rem,
                          'ok': None if rem is None else g <= rem + 1e-6,
                          'assigned': info.get('assigned', True),
                          'reserve': key in joined and g < 0.05})

    total_s = int((steps[-1]['end'] - config.now).total_seconds()) if steps else 0
    return {
        'steps': steps,
        'unplannable': [{'id': u['item'].id, 'label': u['item'].label, 'reason': u['reason'],
                         'item': u['item']} for u in unplannable],
        'manual': [{'id': u['item'].id, 'label': u['item'].label, 'reason': u['reason'],
                    'item': u['item']} for u in manual],
        'warnings': warnings,
        'totals': {
            'duration_s': total_s,
            'print_s': sum(problem.durations),
            'insertions': sim['insertions'],
            'swaps': sim['swaps'],
            'nozzle_changes': nozzle_changes,
            'idle_s': sum(st['idle_s'] for st in steps),
            'grams': gram_rows,
        },
        'cost': sim['cost'],
        'order': [plannable[i].id for i in order],
        'resources': res_info,
        'search_exhausted': problem.exhausted,
        # Wechsel, die schon während des laufenden Drucks möglich sind (stehen auch in steps[0]['actions'])
        'now_actions': list(sim.get('now_actions') or []),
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


def _comeback_reason(problem, order, raw, res_info, a, pos, k, out, off, base_eval):
    """Begründung, wenn eine Spule wieder ins AMS kommt, die in Schritt k rausmusste.

    Rechnet die naheliegende Alternative durch: die Drucke mit dieser Spule vor Schritt k ziehen, sodass sie
    drinbleiben kann. Der Vergleich (Wechsel, Fertigstellung) zeigt, warum der Plan es anders macht."""
    res = a['res']
    name = _res_name(res_info, res)
    reuse = a['moved_from'] if a.get('moved_from') is not None else pos
    need_at = out['moved_from'] if out.get('moved_from') is not None else k
    where = "dort" if need_at == k else f"für Schritt {need_at + 1 + off}"
    if len(raw[need_at]['need']) >= SLOTS:
        why = f'{where} alle Slots gebraucht wurden'
    else:
        # Nicht alle Slots belegt: Eine neue Spule brauchte einen Slot, und diese war am längsten nicht dran
        taker = next((b['res'] for b in raw[k]['actions'] if b['type'] == 'in' and b['slot'] == out['slot']), None)
        what = f' für {_res_name(res_info, taker)}' if taker is not None else ''
        why = f'{where} ein Slot{what} gebraucht wurde und sie erst in Schritt {reuse + 1 + off} wieder dran ist'
    text = f'{name} kommt wieder rein für Schritt {reuse + 1 + off} – musste in Schritt {k + 1 + off} raus, weil {why}'
    # Drucke mit dieser Spule ab dem Wiedereinlegen, bis sie das nächste Mal rausgeht
    n = len(raw)
    nxt_out = next((q for q in range(pos + 1, n)
                    if any(b['type'] == 'out' and b['res'] == res for b in raw[q]['actions'])), n)
    seg = [q for q in range(reuse, nxt_out) if res in raw[q]['need']]
    if not seg:
        return text
    pinned = sorted(p for p in problem.pinned if k <= p <= seg[-1])
    if pinned:               # fixierte Plates bleiben, wo sie sind – kein sinnvoller Vergleich
        nums = ', '.join(str(p + 1 + off) for p in pinned)
        return text + f' (Schritt {nums} ist fixiert)'
    try:
        if not base_eval:
            base_eval.append(problem.evaluate(list(order)))
        b_cost, b_ins, b_end, b_nz = base_eval[0]
        seg_set = set(seg)
        alt = list(order[:k]) + [order[q] for q in seg] + [order[q] for q in range(k, n) if q not in seg_set]
        cost, ins, end, nz = problem.evaluate(alt)
    except Exception:
        return text
    d_ins = ins - b_ins
    ins_txt = (f'spart {-d_ins} Wechsel' if d_ins < 0 else
               'spart keinen Wechsel' if d_ins == 0 else f'kostet {d_ins} Wechsel mehr')
    dt = (end - b_end).total_seconds()
    time_txt = ('wäre gleich schnell fertig' if abs(dt) < 900 else
                f'wäre {fmt_duration(dt)} später fertig' if dt > 0 else f'wäre {fmt_duration(-dt)} früher fertig')
    steps_txt = ('Schritt ' if len(seg) == 1 else 'Schritte ') + ', '.join(str(q + 1 + off) for q in seg)
    text += f'. {steps_txt} stattdessen vor Schritt {k + 1 + off} zu drucken {ins_txt} und {time_txt}'
    # Düsenwechsel nur nennen, wenn sie die Entscheidung beeinflussen (Gewicht > 0)
    d_nz = nz - b_nz if problem.nz_w else 0
    if d_nz > 0:
        text += f', kostet {"außerdem" if d_ins > 0 else "aber"} {_n_nozzle(d_nz)} mehr'
    elif d_nz < 0:
        text += f', spart {"außerdem" if d_ins < 0 else "aber"} {_n_nozzle(-d_nz)}'
    if cost - b_cost >= URGENT_VIOLATION / 2:
        text += _prio_violation_text(d_ins < 0 or dt <= -900 or d_nz < 0)
    elif cost < b_cost - problem.config.stability_margin:
        text += ' – das wäre sogar besser, die Suche hat es nicht gefunden'
    elif cost < b_cost:
        text += ' – das wäre minimal besser; der Plan bleibt aber stabil, solange es keine klare Verbesserung gibt'
    return text


def _prio_violation_text(gain):
    """Anhang für eine Alternative, die gegen die Priorität verstößt. "aber" nur, wenn sie einen Vorteil hätte."""
    return ((', verstößt aber' if gain else ', verstößt außerdem')
            + ' gegen die Priorität „dringend“ bzw. „am niedrigsten“')


def _n_nozzle(n):
    return 'einen Düsenwechsel' if n == 1 else f'{n} Düsenwechsel'


def _nozzle_reason(problem, order, track, pos, off, base_eval):
    """Begründung für den Düsenwechsel vor Schritt pos.

    Warum hier: die Plate ist für eine andere Düse geslicet. War die neue Düse vorher schon eingebaut (oder
    wird die alte später wieder gebraucht), rechnet sie die naheliegende Alternative durch – die Drucke mit
    dieser Düse vor den Wechsel weg von ihr ziehen – und nennt den Vergleich."""
    keys = problem.nz_keys
    _, before, after = track[pos]
    to_label = nozzle_label(keys[after], long=True)
    text = (f'Schritt {pos + 1 + off} ist für {to_label} geslicet, eingebaut ist '
            f'{nozzle_label(keys[before], long=True)}')
    n = len(order)
    # Wird die alte Düse später wieder eingebaut? → kurzer Verweis (der Vergleich steht dort)
    back = next((q for q in range(pos + 1, n) if track[q][0] and compatible(keys[track[q][2]], keys[before])), None)
    # War die neue Düse vorher schon eingebaut? Dann den Wechsel weg von ihr suchen (k) – davor wäre Platz gewesen
    k = None
    for q in range(pos - 1, -1, -1):
        if track[q][0] and compatible(keys[track[q][1]], keys[after]):
            k = q
            break
    if k is None or not problem.nz_w:
        if back is not None:
            text += f' – {nozzle_label(keys[before], long=True)} kommt in Schritt {back + 1 + off} wieder rein'
        if not problem.nz_w and (k is not None or back is not None):
            # Gewicht 0: Der Planer zieht Drucke mit gleicher Düse nicht gezielt zusammen – ein Vergleich
            # „spart einen Düsenwechsel“ läse sich sonst wie ein Fehler
            text += ('; nach Düse gebündelt wird nicht (Einstellung „1 Düsenwechsel zählt wie … Spulenwechsel“ '
                     'steht auf 0)')
        return text
    text += (f'; {to_label} war bis Schritt {k + off} eingebaut' if k + off else
             f'; {to_label} war vor Schritt 1 eingebaut')
    # Fixierter Schritt: Der Wechsel steht fest, ein Vergleich mit dem Vorziehen ergäbe keinen Sinn
    if pos in problem.pinned:
        return text + f' (Schritt {pos + 1 + off} ist fixiert)'
    # Drucke mit dieser Düse ab hier bis zum nächsten Düsenwechsel – fixierte bleiben, wo sie sind
    nxt = next((q for q in range(pos + 1, n) if track[q][0]), n)
    seg = [q for q in range(pos, nxt) if problem.item_nz[order[q]] and q not in problem.pinned]
    seg_set = set(seg)
    alt = list(order[:k]) + [order[q] for q in seg] + [order[q] for q in range(k, n) if q not in seg_set]
    # Fixierte Plates, die dabei ihren Platz verlören (dazwischen oder im verschobenen Block) – dann gibt es
    # keinen sinnvollen Vergleich
    pinned = sorted(p for p in problem.pinned if alt[p] != order[p])
    if pinned:
        nums = ', '.join(str(p + 1 + off) for p in pinned)
        return text + f' (Schritt {nums} ist fixiert)'
    try:
        if not base_eval:
            base_eval.append(problem.evaluate(list(order)))
        b_cost, b_ins, b_end, b_nz = base_eval[0]
        cost, ins, end, nz = problem.evaluate(alt)
    except Exception:
        return text
    d_nz, d_ins = nz - b_nz, ins - b_ins
    nz_txt = (f'spart {_n_nozzle(-d_nz)}' if d_nz < 0 else
              'spart keinen Düsenwechsel' if d_nz == 0 else f'kostet {_n_nozzle(d_nz)} mehr')
    parts = [nz_txt]
    if d_ins:
        parts.append(f'kostet {d_ins} Spulenwechsel mehr' if d_ins > 0 else f'spart {-d_ins} Spulenwechsel')
    dt = (end - b_end).total_seconds()
    parts.append('wäre gleich schnell fertig' if abs(dt) < 900 else
                 f'wäre {fmt_duration(dt)} später fertig' if dt > 0 else f'wäre {fmt_duration(-dt)} früher fertig')
    steps_txt = ('Schritt ' if len(seg) == 1 else 'Schritte ') + ', '.join(str(q + 1 + off) for q in seg)
    text += (f'. {steps_txt} stattdessen vor Schritt {k + 1 + off} zu drucken '
             + ', '.join(parts[:-1]) + f' und {parts[-1]}')
    if cost - b_cost >= URGENT_VIOLATION / 2:
        text += _prio_violation_text(d_nz < 0 or d_ins < 0 or dt <= -900)
    elif cost < b_cost - problem.config.stability_margin:
        text += ' – das wäre sogar besser, die Suche hat es nicht gefunden'
    elif cost < b_cost:
        text += ' – das wäre minimal besser; der Plan bleibt aber stabil, solange es keine klare Verbesserung gibt'
    return text


def _describe(problem, items, order, sim, res_info, config, retire=(), replaced=None, joined=None,
              substitutions=None):
    replaced = replaced or {}
    joined = joined or {}
    substitutions = substitutions or {}
    off = config.step_offset or 0
    steps = []
    raw = sim['steps']
    # Befüllung: Erst-Einlagen in anfangs leere Slots auf Schritt 1 vorziehen – auch Nachfüllspulen,
    # die dazukommen (die alte bleibt drin); nur ein Austausch einer leeren Spule bleibt an seiner Stelle.
    # Nicht vorziehen, wenn die Spule vorher schon (in einem anderen Slot) im AMS lag – sonst stünde sie
    # zwischendurch doppelt drin (kommt bei veralteten Slot-Hinweisen eines eingefrorenen Plans vor).
    now_actions = sim.get('now_actions') or []          # schon während des laufenden Drucks
    initially_empty = {s for s in range(SLOTS) if problem.initial[s] is None} - {a['slot'] for a in now_actions}
    first_fill = {}
    present = {k for k in problem.initial if k is not None} | {a['res'] for a in now_actions if a['type'] == 'in'}
    for st in raw:
        for a in st['actions']:
            swap_in = a['type'] == 'in' and a['res'] in replaced and a['res'] not in joined
            if (a['type'] == 'in' and a['slot'] in initially_empty and a['slot'] not in first_fill
                    and not swap_in and a['res'] not in present):
                first_fill[a['slot']] = (st['pos'], a)
            elif a['type'] == 'out':
                initially_empty.discard(a['slot'])
            if swap_in:
                initially_empty.discard(a['slot'])
        present |= {k for k in st['ams_after'] if k is not None}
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
    # Düse entlang der Reihenfolge; ihre Wechselzeit zählt wie in der Bewertung zur Zeit vor dem Start
    # (auch ohne Düsen an den Plates: dann druckt jeder Schritt mit der eingebauten)
    track = problem.nozzle_track(order) if problem.nz_any or problem.nz0 else None
    extra = ([problem.nz_time * c for c, _, _ in track] if track and problem.nz_time else None)
    tl, tinfo = problem._timeline(order, shown_ins, extra, detail=True)
    base = problem.now
    ams = list(problem.initial)
    for a in now_actions:
        ams[a['slot']] = a['res'] if a['type'] == 'in' else None
    ext_loaded = []          # zuletzt eingelegte externe Spule(n)
    # Wo welche Spule rausgeht – für "kommt wieder rein"-Begründungen
    outs_by_res = {}
    for st in raw:
        for a in st['actions']:
            if a['type'] == 'out' and a['res'] is not None:
                outs_by_res.setdefault(a['res'], []).append((st['pos'], a))
    base_eval = []           # Bewertung des Plans selbst, erst bei Bedarf berechnet
    for st in raw:
        pos, idx = st['pos'], st['idx']
        it = items[idx]
        # Externe Spulen dieses Schritts – ggf. schon die Ersatzspule, wenn die alte nicht mehr reicht
        ext = [substitutions.get((pos, r), r) for r in it.external]
        ext_in = [r for r in ext if r not in ext_loaded]
        if ext:
            ext_loaded = list(ext)
        actions = [a for a in st['actions'] if (pos, a['slot']) not in moved or a['type'] != 'in']
        fill = []
        if pos == 0:
            fill = [a for _, a in prefetch]
            actions = list(now_actions) + list(actions) + fill
        for a in actions:
            if a['type'] == 'in':
                ams[a['slot']] = a['res']
            elif a['type'] == 'out':
                ams[a['slot']] = None
        reasons = []
        outs = [a for a in actions if a['type'] == 'out']
        ins = [a for a in actions if a['type'] == 'in']
        parts, parts_now = [], []
        for a in outs:
            (parts_now if a.get('now') else parts).append(f'{_res_text(res_info, a["res"])} raus')
        for a in ins:
            (parts_now if a.get('now') else parts).append(f'{_res_text(res_info, a["res"])} rein (Slot {a["slot"] + 1})')
        for r in ext_in:
            parts.append(f'{_res_text(res_info, r)} als externe Spule einlegen')
        if parts_now:
            text = 'Jetzt schon, während der laufende Druck läuft: ' + ', '.join(parts_now)
            action_text = text + (' · vor dem Start: ' + ', '.join(parts) if parts else '')
        else:
            action_text = ', '.join(parts) if parts else 'keine AMS-Änderung'
        nozzle_change = None
        if track and track[pos][0]:
            _, nz_from, nz_to = track[pos]
            fk, tk = problem.nz_keys[nz_from], problem.nz_keys[nz_to]
            nozzle_change = {'from': fk, 'to': tk, 'from_label': nozzle_label(fk, long=True),
                             'to_label': nozzle_label(tk, long=True)}
            nozzle_change['text'] = f'Düse wechseln: {nozzle_change["from_label"]} → {nozzle_change["to_label"]}'
            nozzle_change['why'] = _nozzle_reason(problem, order, track, pos, off, base_eval)
            action_text = nozzle_change['text'] + (' · ' + action_text if parts or parts_now else '')
        if nozzle_change:
            reasons.append(nozzle_change['why'])
        for a in outs:
            name = _res_name(res_info, a['res'])
            # "leer" nur, wenn sie danach nicht mehr gebraucht wird: Eine Spule, die erst später aufgebraucht
            # wird (z. B. als Nachfüllpaar), geht hier nur raus, weil sie bis dahin nicht dran ist
            if a['res'] in retire and a.get('next_use') is None:
                reasons.append(f'{name} raus, weil laut Prognose leer bzw. nicht mehr ausreichend')
            elif isinstance(a['res'], str) and a['res'].startswith('unknown:'):
                reasons.append(f'Slot {a["slot"] + 1} raus, weil die Belegung unbekannt ist und der Slot gebraucht wird')
            elif a.get('next_use') is None:
                reasons.append(f'{name} raus, weil im Plan nicht mehr gebraucht')
            else:
                reasons.append(f'{name} raus, weil erst wieder in Schritt {a["next_use"] + 1 + off} gebraucht')
        for a in ins:
            if a.get('moved_from') is not None:
                mk = a['moved_from']
                z = None
                for t_chk in (tl[mk][0], tl[mk][0] - max(1, config.change_s)):
                    z = problem._zone_at(t_chk) if problem.zones_s else None
                    if z is not None:
                        break
                zname = problem.zones_s[z][2] if z is not None else 'der Abwesenheit'
                if a.get('now'):
                    reasons.append(f'{_res_name(res_info, a["res"])} schon während des laufenden Drucks rein – '
                                   f'Slot {a["slot"] + 1} wird dabei nicht gebraucht, und vor {zname} '
                                   f'(Schritt {a["moved_from"] + 1 + off}) ist dann kein Wechsel nötig')
                else:
                    reasons.append(f'{_res_name(res_info, a["res"])} schon jetzt rein, damit vor {zname} '
                                   f'(Schritt {a["moved_from"] + 1 + off}) kein Wechsel nötig ist')
            if a['res'] in joined:
                old, jpos, sure = joined[a['res']]
                if sure:
                    reasons.append(f'{_res_name(res_info, a["res"])} als Nachfüllspule zu {_res_name(res_info, old)} – '
                                   f'in Schritt {jpos + 1 + off} wird {_res_name(res_info, old)} aufgebraucht, '
                                   f'der Drucker füllt automatisch nach')
                else:
                    reasons.append(f'{_res_name(res_info, a["res"])} vorsorglich als Nachfüllspule zu '
                                   f'{_res_name(res_info, old)} – in Schritt {jpos + 1 + off} wird '
                                   f'{_res_name(res_info, old)} knapp, der Drucker füllt bei Bedarf automatisch nach')
            elif a['res'] in replaced:
                reasons.append(f'{_res_name(res_info, a["res"])} als Ersatz für '
                               f'{_res_name(res_info, replaced[a["res"]])}, die nicht mehr reicht')
            else:
                earlier = [(k, o) for k, o in outs_by_res.get(a['res'], ()) if k < pos]
                if earlier:
                    k, out = earlier[-1]
                    why = _comeback_reason(problem, order, raw, res_info, a, pos, k, out, off, base_eval)
                    a['why'] = why
                    reasons.append(why)
        if pos == 0 and fill:
            reasons.append('Befüllung des AMS für die nächsten Schritte')
        if pos > 0:
            prev_need = set(raw[pos - 1]['need'])
            shared = [r for r in st['need'] if r in prev_need]
            if shared and not ins:
                names = ' + '.join(_res_short(res_info, r) for r in shared)
                reasons.append(f'direkt nach Schritt {pos + off}, weil beide {names} nutzen')
            elif shared:
                names = ' + '.join(_res_short(res_info, r) for r in shared)
                reasons.append(f'nach Schritt {pos + off}, weil {names} schon im AMS ist')
        for new, (old, jpos, sure) in joined.items():
            if jpos == pos and not any(a['type'] == 'in' and a['res'] == new for a in ins):
                if sure:
                    reasons.append(f'{_res_name(res_info, old)} wird hier aufgebraucht, {_res_name(res_info, new)} '
                                   f'liegt als Nachfüllspule mit im AMS')
                else:
                    reasons.append(f'{_res_name(res_info, old)} wird hier knapp, {_res_name(res_info, new)} '
                                   f'liegt vorsorglich als Nachfüllspule mit im AMS')
        if ext:
            reasons.append(f'{" + ".join(_res_name(res_info, r) for r in ext)} läuft über die externe '
                           f'Spule (kein AMS-Slot)' + ('' if ext_in else ', liegt schon ein'))
            for r in ext_in:
                if r in replaced:
                    reasons.append(f'{_res_name(res_info, r)} als Ersatz für '
                                   f'{_res_name(res_info, replaced[r])}, die nicht mehr reicht')
        if it.pin is not None:
            reasons.append(f'fixiert an Position {pos + 1 + off}')
        if it.priority == 'dringend':
            reasons.append('nach vorne wegen Priorität dringend')
        elif it.priority == 'hoch':
            reasons.append('nach vorne wegen Priorität hoch')
        elif it.priority == 'niedrig':
            reasons.append('eher nach hinten wegen Priorität niedrig')
        elif it.priority == 'niedrigst':
            reasons.append('ganz nach hinten wegen Priorität am niedrigsten')
        warns = []
        ti = tinfo[pos]
        if ti['through']:
            reasons.append(f'läuft während {" + ".join(dict.fromkeys(ti["through"]))} durch '
                           f'({fmt_duration(it.duration_s)})')
        step_extra = extra[pos] if extra else 0
        z = (problem._zone_at(tl[pos][0] - max(1, config.change_s * shown_ins[pos] + step_extra))
             if problem.zones_s else None)
        if z is not None and nozzle_change:
            warns.append(f'Düsenwechsel direkt vor {problem.zones_s[z][2]} – lässt sich nicht vorziehen (die Düse '
                         f'wird vom Druck davor gebraucht) oder eine andere Reihenfolge wäre deutlich schlechter')
        if z is not None and any(a['type'] == 'in' and a.get('moved_from') is None for a in actions):
            warns.append(f'Spulenwechsel direkt vor {problem.zones_s[z][2]} – ließ sich nicht vorziehen '
                         f'(Slot wird vorher noch gebraucht) oder eine andere Reihenfolge wäre deutlich schlechter')
        unassigned = [r for r in st['need'] if not res_info.get(r, {}).get('assigned', True)]
        if unassigned:
            warns.append('nicht zugeordnet: ' + ', '.join(_res_text(res_info, r) for r in unassigned))
        start, end = base + timedelta(seconds=tl[pos][0]), base + timedelta(seconds=tl[pos][1])
        idle = None
        if ti['idle'] >= 60:
            change = config.change_s * shown_ins[pos] + step_extra
            idle = {'from': start - timedelta(seconds=change + ti['idle']),
                    'to': start - timedelta(seconds=change), 'name': ti['wait_name']}
        steps.append({
            'n': pos + 1 + off,
            'pos': pos,
            'item': it,
            'id': it.id,
            'label': it.label,
            'duration_s': it.duration_s,
            'start': start,
            'end': end,
            'actions': actions,
            'action_text': action_text,
            'ams_after': list(ams),
            'need': list(st['need']),
            'external': ext,
            'external_in': ext_in,
            'reasons': reasons,
            'warnings': warns,
            'through': list(dict.fromkeys(ti['through'])),
            'idle': idle,
            'idle_s': ti['idle'],
            'pinned': it.pin is not None,
            'nozzle': problem.nz_keys[track[pos][2]] if track else None,
            'nozzle_change': nozzle_change,
        })
    return steps
