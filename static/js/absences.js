/* Abwesenheiten: Wochenkalender ([data-absence-calendar]) und Popup (_absence_modal.html).
   Alle Zeiten sind Ortszeit ohne Zeitzone ('2026-12-24T16:00'), gerechnet wird in Minuten – die Browser-Zeitzone
   und die Zeitumstellung spielen damit keine Rolle. Die Termine einer Woche liefert der Server, gerechnet mit
   derselben Logik wie im Planer. */
(function () {
    'use strict';
    var DAYS = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So'];
    var DAY = 1440, WEEK = 7 * DAY, SNAP = 15;
    var API = '/api/plan/absences';

    function $(id) { return document.getElementById(id); }
    function esc(t) {
        return String(t).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }
    function api(path, method, body) {
        return fetch(API + path, {
            method: method || 'GET', cache: 'no-store',
            headers: body ? { 'Content-Type': 'application/json', 'Accept': 'application/json' } : { 'Accept': 'application/json' },
            body: body ? JSON.stringify(body) : undefined
        }).then(function (r) {
            // Sitzung abgelaufen: Weiterleitung zur Anmeldung kommt als HTML zurück
            if (r.redirected) throw new Error('Bitte neu anmelden.');
            return r.json().catch(function () { return {}; }).then(function (data) {
                if (!r.ok) throw new Error(data.error || ('Fehler ' + r.status));
                return data;
            });
        });
    }

    // ── Zeitrechnung ──
    function pad(n) { return ('0' + n).slice(-2); }
    function hhmm(m) { return pad(Math.floor(m / 60)) + ':' + pad(m % 60); }
    function toMin(iso) {
        var m = /^(\d{4})-(\d\d)-(\d\d)(?:T(\d\d):(\d\d))?/.exec(iso || '');
        return m ? Date.UTC(+m[1], m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0)) / 60000 : null;
    }
    function toIso(min) { return new Date(min * 60000).toISOString().slice(0, 16); }
    function weekday(iso) { return (new Date(toMin(iso) * 60000).getUTCDay() + 6) % 7; }
    function dayLabel(iso) { return DAYS[weekday(iso)] + ' ' + iso.slice(8, 10) + '.' + iso.slice(5, 7) + '.'; }
    function browserNow() {
        var d = new Date();
        return toIso(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate(), d.getHours(), d.getMinutes()) / 60000);
    }
    function clock(t) { var m = /^(\d\d):(\d\d)/.exec(t || ''); return m ? m[1] * 60 + (+m[2]) : null; }
    function daysText(days) {
        // [0,1,2,3] → "Mo–Do", [0,2] → "Mo, Mi"
        if (days.length === 7) return 'täglich';
        var out = [], i = 0;
        while (i < days.length) {
            var j = i;
            while (j + 1 < days.length && days[j + 1] === days[j] + 1) j++;
            out.push(j - i >= 2 ? DAYS[days[i]] + '–' + DAYS[days[j]]
                : days.slice(i, j + 1).map(function (d) { return DAYS[d]; }).join(', '));
            i = j + 1;
        }
        return out.join(', ');
    }
    function pauseText(a, now) {
        if (!a.pause_until || a.pause_until <= now) return '';
        return a.pause_from && a.pause_from > now ? 'Pause ab ' + dayLabel(a.pause_from) : 'pausiert bis ' + dayLabel(a.pause_until);
    }

    // ── Popup ──
    var modal = $('absenceModal');
    var isAdmin = !!modal && modal.dataset.admin === '1';
    var cur = null;      // {kind: 'new'|'once'|'series', id, date, series, skipped, original, now, done}

    function show(name, on) {
        modal.querySelectorAll('[data-abs-show="' + name + '"]').forEach(function (el) { el.classList.toggle('d-none', !on); });
    }
    function scope() { return $('absScopeSeries').checked ? 'series' : 'one'; }
    function asSeries() { return cur.kind === 'series' ? scope() === 'series' : $('absRepeat').checked; }
    function error(text) {
        $('absError').textContent = text || '';
        $('absError').classList.toggle('d-none', !text);
        if (text) $('absError').scrollIntoView({ block: 'nearest' });
    }
    function layout() {
        var series = asSeries(), skipped = cur.kind === 'series' && !series && cur.skipped;
        show('scope', cur.kind === 'series' && !!cur.date);
        show('repeat', cur.kind !== 'series' && isAdmin);
        show('skipped', skipped);
        show('fields', !skipped);
        show('once', !series);
        show('series', series);
        $('absPauseBox').classList.toggle('d-none', cur.kind !== 'series');
        $('absSave').classList.toggle('d-none', skipped);
        $('absDelete').classList.toggle('d-none', cur.kind === 'new' || skipped);
        $('absDelete').textContent = cur.kind !== 'series' ? 'Löschen' : series ? 'Serie löschen' : 'Fällt aus';
        $('absTitle').textContent = cur.kind === 'new' ? 'Abwesenheit eintragen' : 'Abwesenheit bearbeiten';
        duration();
    }
    function duration() {
        var s = clock($('absStart').value), e = clock($('absEnd').value), text = '';
        if (s !== null && e !== null && s !== e) {
            var len = (e - s + DAY) % DAY;
            text = 'Dauer ' + Math.floor(len / 60) + ' h' + (len % 60 ? ' ' + (len % 60) + ' min' : '') +
                (e < s ? ' · endet am Folgetag' : '');
        }
        $('absDuration').textContent = text;
    }
    function setDays(days) {
        modal.querySelectorAll('[data-abs-day]').forEach(function (b) { b.checked = days.indexOf(+b.value) >= 0; });
    }
    function getDays() {
        return Array.prototype.filter.call(modal.querySelectorAll('[data-abs-day]'), function (b) { return b.checked; })
            .map(function (b) { return +b.value; });
    }
    function setSeriesTimes(from, until) {
        $('absStart').value = from.slice(11, 16);
        $('absEnd').value = until.slice(11, 16);
    }
    function drawSkips() {
        var today = cur.now.slice(0, 10);
        var list = ((cur.series || {}).skip || []).filter(function (d) { return d >= today; });
        $('absSkips').innerHTML = list.length ? '<div class="mb-1">Fällt aus am:</div><div class="d-flex flex-wrap gap-1">' + list.map(function (d) {
            return '<button type="button" class="btn btn-sm btn-outline-secondary" data-abs-restore="' + esc(d) + '" title="Termin wiederherstellen">' +
                esc(dayLabel(d)) + ' <i class="bi bi-arrow-counterclockwise"></i><span class="visually-hidden"> wiederherstellen</span></button>';
        }).join('') + '</div>' : '';
    }

    /* opts: {from, until} neu · {block, from?, until?} Termin aus dem Kalender (ggf. verschoben) · {series} ganze
       Serie; dazu now (Ortszeit des Servers), list (alle Serien) und done (nach dem Speichern). */
    function openDialog(opts) {
        if (!modal) return;
        var b = opts.block, series = opts.series || null;
        if (b && b.kind === 'series') {
            series = (opts.list || []).filter(function (a) { return a.id === b.id; })[0] || null;
        }
        cur = {
            kind: b ? b.kind : series ? 'series' : 'new', id: b ? b.id : series ? series.id : null,
            date: b ? b.date : null, skipped: !!(b && b.skipped), series: series,
            now: opts.now || browserNow(), done: opts.done
        };
        error('');
        var from = opts.from || (b && b.start) || '', until = opts.until || (b && b.end) || '';
        if (!b && !series && !from) {
            // ohne Kalender („Weg“): ab der nächsten Viertelstunde
            from = toIso(Math.ceil(toMin(cur.now) / SNAP) * SNAP);
            until = toIso(toMin(from) + 240);
        }
        $('absName').value = b ? b.name : series ? series.name : '';
        $('absFrom').value = from;
        $('absUntil').value = until;
        $('absNoChange').checked = !!(b ? b.no_change_before : series && series.no_change_before);
        $('absRepeat').checked = false;
        $('absValidBox').open = $('absPauseBox').open = false;
        $('absValidFrom').value = (series && series.valid_from) || '';
        $('absValidUntil').value = (series && series.valid_until) || '';
        $('absPauseFrom').value = (series && series.pause_from) || '';
        $('absPauseUntil').value = (series && series.pause_until) || '';
        if (series) {
            var moved = b && (from !== b.start || until !== b.end);
            var days = series.days.slice();
            $('absStart').value = series.start;
            $('absEnd').value = series.end;
            if (moved) {
                setSeriesTimes(from, until);
                // auf einen anderen Tag gezogen: dieser Wochentag wandert mit
                var oldDay = weekday(b.start), newDay = weekday(from);
                if (oldDay !== newDay) days = days.filter(function (d) { return d !== oldDay; }).concat(newDay);
            }
            setDays(days);
        } else {
            setDays(from ? [weekday(from)] : []);
            if (from) setSeriesTimes(from, until);
        }
        $('absValidInfo').textContent = [series && series.valid_from ? 'ab ' + dayLabel(series.valid_from) : '',
            series && series.valid_until ? 'bis ' + dayLabel(series.valid_until) : ''].filter(Boolean).join(' ');
        $('absPauseInfo').textContent = series ? pauseText(series, cur.now) : '';
        $('absScopeOneLabel').textContent = b ? 'Nur ' + dayLabel(b.date) : 'Nur dieser Termin';
        // Ganz pausierter Termin: das Naheliegende ist, die Pause der Serie zu ändern
        var paused = !!b && b.kind === 'series' && !b.skipped && !b.parts.length;
        $('absScopeSeries').disabled = !isAdmin;
        var whole = (!b || paused) && isAdmin;
        $('absScopeSeries').checked = whole;
        $('absScopeOne').checked = !whole;
        if (paused) $('absPauseBox').open = true;
        drawSkips();
        cur.original = JSON.stringify([b && b.name, b && b.start, b && b.end, !!(b && b.no_change_before)]);
        layout();
        bootstrap.Modal.getOrCreateInstance(modal).show();
    }

    function busy(on) { ['absSave', 'absDelete', 'absRestore'].forEach(function (id) { $(id).disabled = on; }); }
    function finish(request) {
        error('');
        busy(true);
        request.then(function () {
            var done = cur.done;
            bootstrap.Modal.getOrCreateInstance(modal).hide();
            if (done) done();
        }).catch(function (err) { error(err.message || String(err)); }).then(function () { busy(false); });
    }
    function onceData() {
        return { name: $('absName').value, from: $('absFrom').value, until: $('absUntil').value, no_change_before: $('absNoChange').checked };
    }
    function save() {
        var id = cur.id ? '/' + encodeURIComponent(cur.id) : '';
        if (!asSeries()) {
            var once = onceData();
            if (!once.from || !once.until) { error('Bitte Beginn und Ende mit Datum und Uhrzeit angeben.'); return; }
            if (cur.kind === 'new') return finish(api('/once', 'POST', once));
            if (cur.kind === 'once') return finish(api('/once' + id, 'PUT', once));
            // Unverändert gespeichert: keine Ausnahme anlegen
            if (JSON.stringify([once.name, once.from, once.until, once.no_change_before]) === cur.original) {
                bootstrap.Modal.getOrCreateInstance(modal).hide();
                return;
            }
            return finish(api('/series' + id + '/skip', 'POST', { date: cur.date, replace: once }));
        }
        var data = {
            name: $('absName').value, days: getDays(), start: $('absStart').value, end: $('absEnd').value,
            no_change_before: $('absNoChange').checked, valid_from: $('absValidFrom').value, valid_until: $('absValidUntil').value
        };
        if (cur.kind !== 'series') {
            if (cur.kind === 'once') data.once_id = cur.id;
            return finish(api('/series', 'POST', data));
        }
        data.pause_from = $('absPauseFrom').value;
        data.pause_until = $('absPauseUntil').value;
        finish(api('/series' + id, 'PUT', data));
    }

    if (modal) {
        $('absenceForm').addEventListener('submit', function (e) { e.preventDefault(); if (!$('absSave').disabled) save(); });
        modal.querySelectorAll('[name=abs_scope]').forEach(function (r) { r.addEventListener('change', function () { error(''); layout(); }); });
        $('absRepeat').addEventListener('change', function () {
            var from = $('absFrom').value, until = $('absUntil').value;
            if (this.checked && from) {
                setDays([weekday(from)]);
                if (until) setSeriesTimes(from, until);
                // In einer späteren Woche eingetragen: gilt ab dieser Woche, nicht schon ab heute
                var monday = toMin(from.slice(0, 10)) - weekday(from) * DAY;
                $('absValidFrom').value = monday > toMin(cur.now) ? toIso(monday).slice(0, 10) : '';
                $('absValidInfo').textContent = $('absValidFrom').value ? 'ab ' + dayLabel($('absValidFrom').value) : '';
            }
            error('');
            layout();
        });
        $('absStart').addEventListener('input', duration);
        $('absEnd').addEventListener('input', duration);
        // Beginn verschoben: Dauer beibehalten
        var lastFrom = null;
        $('absFrom').addEventListener('focus', function () { lastFrom = this.value; });
        $('absFrom').addEventListener('change', function () {
            var a = toMin(lastFrom), b = toMin(this.value), u = toMin($('absUntil').value);
            if (a !== null && b !== null && u !== null && u > a && u <= b) $('absUntil').value = toIso(b + u - a);
            lastFrom = this.value;
        });
        $('absPauseClear').addEventListener('click', function () { $('absPauseFrom').value = $('absPauseUntil').value = ''; });
        $('absRestore').addEventListener('click', function () {
            finish(api('/series/' + encodeURIComponent(cur.id) + '/skip/' + cur.date, 'DELETE'));
        });
        $('absDelete').addEventListener('click', function () {
            var id = encodeURIComponent(cur.id);
            if (cur.kind === 'once') return finish(api('/once/' + id, 'DELETE'));
            if (scope() === 'one') return finish(api('/series/' + id + '/skip', 'POST', { date: cur.date }));
            if (confirm('Die ganze Serie „' + cur.series.name + '“ löschen?')) finish(api('/series/' + id, 'DELETE'));
        });
        modal.addEventListener('click', function (e) {
            var h = e.target.closest('[data-abs-hours]');
            if (h && $('absFrom').value) $('absUntil').value = toIso(toMin($('absFrom').value) + h.dataset.absHours * 60);
            var r = e.target.closest('[data-abs-restore]');
            if (r) finish(api('/series/' + encodeURIComponent(cur.id) + '/skip/' + r.dataset.absRestore, 'DELETE'));
        });
    }

    // ── Kalender ──
    function pos(a, b) { return 'left:' + (a / DAY * 100) + '%;width:' + ((b - a) / DAY * 100) + '%'; }
    /** Zeitraum (Minuten der Woche) auf die Tageszeilen verteilen: [[tag, von, bis], …] */
    function segments(from, to) {
        var out = [];
        for (var d = Math.max(0, Math.floor(from / DAY)); d < 7 && d * DAY < to; d++) {
            var a = Math.max(from - d * DAY, 0), b = Math.min(to - d * DAY, DAY);
            if (b > a) out.push([d, a, b]);
        }
        return out;
    }
    /** Überlappende Termine in Spuren übereinander legen: setzt lane und lanes je Termin. */
    function lanes(blocks) {
        var group = [], end = -Infinity;
        function close() {
            var n = group.reduce(function (m, b) { return Math.max(m, b.lane + 1); }, 0);
            group.forEach(function (b) { b.lanes = n; });
        }
        blocks.forEach(function (b) {
            if (b.from >= end) { close(); group = []; end = -Infinity; }
            var used = group.filter(function (g) { return g.to > b.from; }).map(function (g) { return g.lane; });
            b.lane = 0;
            while (used.indexOf(b.lane) >= 0) b.lane++;
            group.push(b);
            end = Math.max(end, b.to);
        });
        close();
    }

    function Calendar(root) {
        var data = null, start = null, drag = null, token = 0;
        var reloadPage = root.dataset.absenceCalendar === 'reload';
        var KEY = 'pcc-absence-week';
        root.innerHTML =
            '<div class="ac-head"><div class="btn-group btn-group-sm">' +
            '<button type="button" class="btn btn-outline-secondary" data-ac="prev" aria-label="Vorherige Woche"><i class="bi bi-chevron-left"></i></button>' +
            '<button type="button" class="btn btn-outline-secondary" data-ac="today">Heute</button>' +
            '<button type="button" class="btn btn-outline-secondary" data-ac="next" aria-label="Nächste Woche"><i class="bi bi-chevron-right"></i></button></div>' +
            '<div class="ac-title" aria-live="polite"></div>' +
            '<button type="button" class="btn btn-sm btn-primary" data-ac="add"><i class="bi bi-plus-lg"></i> Abwesenheit</button></div>' +
            '<div class="ac-body"><div class="text-body-secondary small py-4 text-center">Lädt …</div></div>';
        var body = root.querySelector('.ac-body'), title = root.querySelector('.ac-title');

        function load(monday) {
            var mine = ++token;
            return api('/week' + (monday ? '?start=' + encodeURIComponent(monday) : '')).then(function (d) {
                if (mine !== token) return;      // inzwischen weitergeblättert
                data = d;
                start = d.monday;
                render();
            }).catch(function (err) {
                if (mine !== token) return;
                body.innerHTML = '<div class="alert alert-warning py-2 small mb-0">' + esc(err.message || err) + '</div>';
            });
        }
        function changed() {
            if (!reloadPage) return load(start);
            // Im Planer ändert sich der Ablauf mit: Seite neu laden, Woche und offene Karte merken
            try { sessionStorage.setItem(KEY, start || ''); } catch (e) { /* privater Modus */ }
            location.reload();
        }
        function open(opts) {
            opts.now = data.now_iso;
            opts.list = data.series;
            opts.done = changed;
            openDialog(opts);
        }

        function render() {
            title.innerHTML = '<strong>KW ' + data.kw + '</strong> <span>' + esc(data.range) + '</span>';
            root.querySelector('[data-ac="today"]').disabled = data.current;
            var live = data.blocks.filter(function (b) { return !b.skipped; });
            lanes(live);
            var rows = data.days.map(function () { return { html: '', lanes: 1 }; });
            live.forEach(function (b) {
                segments(b.from, b.to).forEach(function (s) { rows[s[0]].lanes = Math.max(rows[s[0]].lanes, b.lanes); });
            });
            data.blocks.forEach(function (b, i) {
                var segs = segments(b.from, b.to);
                // Beschriftung nur im längsten Stück, sonst steht eine Nacht doppelt da
                var main = segs.reduce(function (m, s) { return s[2] - s[1] > m[2] - m[1] ? s : m; }, segs[0]);
                segs.forEach(function (s) {
                    var top = b.skipped ? 0 : b.lane / b.lanes, h = b.skipped ? 1 : 1 / b.lanes;
                    var solid = b.parts.map(function (p) { return [Math.max(p[0] - s[0] * DAY, s[1]), Math.min(p[1] - s[0] * DAY, s[2])]; })
                        .filter(function (p) { return p[1] > p[0]; });
                    var cut = solid.length !== 1 || solid[0][0] !== s[1] || solid[0][1] !== s[2];
                    var label = b.name + (b.skipped ? ' – fällt aus' : !solid.length ? ' – pausiert' : '');
                    var len = s[2] - s[1];
                    // Ausgefallener Termin unter seinem Ersatz: ohne Text, sonst schaut nur ein Rest davon hervor
                    var covered = b.skipped && live.some(function (o) { return o.from < b.to && o.to > b.from; });
                    var from = b.from >= s[0] * DAY, to = b.to <= (s[0] + 1) * DAY;
                    rows[s[0]].html += '<div class="ac-block ac-' + b.kind + (cut ? ' ac-cut' : '') + (b.skipped ? ' ac-skipped' : '') +
                        '" role="button" tabindex="' + (s === main ? 0 : -1) + '" data-block="' + i + '" style="' + pos(s[1], s[2]) +
                        ';top:' + (top * 100) + '%;height:' + (h * 100) + '%" title="' + esc(label + ' · ' + dayLabel(b.start) + ' ' + b.start.slice(11) +
                        ' – ' + (b.end.slice(0, 10) !== b.start.slice(0, 10) ? dayLabel(b.end) + ' ' : '') + b.end.slice(11)) + '">' +
                        (cut ? solid.map(function (p) {
                            return '<i class="ac-part" style="left:' + ((p[0] - s[1]) / len * 100) + '%;width:' + ((p[1] - p[0]) / len * 100) + '%"></i>';
                        }).join('') : '') +
                        (len >= 60 && !covered ? '<span>' + esc(label) + '</span>' : '') +
                        (!b.skipped && from ? '<b class="ac-grip ac-grip-l" data-grip="from"></b>' : '') +
                        (!b.skipped && to ? '<b class="ac-grip ac-grip-r" data-grip="to"></b>' : '') + '</div>';
                });
            });
            data.zones.forEach(function (z) {
                segments(z[0], z[1]).forEach(function (s) {
                    rows[s[0]].html += '<i class="ac-zone" style="' + pos(s[1], s[2]) + '"></i>';
                });
            });
            if (data.now !== null) {
                rows[Math.floor(data.now / DAY)].html += '<i class="ac-now" style="left:' + (data.now % DAY / DAY * 100) + '%"></i>';
            }
            var html = '<div class="ac-row ac-scale-row"><span></span><div class="ac-scale">' +
                [0, 3, 6, 9, 12, 15, 18, 21, 24].map(function (h) { return '<span style="left:' + (h / 24 * 100) + '%">' + h + '</span>'; }).join('') + '</div></div>';
            data.days.forEach(function (d, i) {
                html += '<div class="ac-row' + (d.today ? ' ac-today' : '') + '"><span class="ac-day">' + d.label + '<small>' + d.short + '</small></span>' +
                    '<div class="ac-track" data-day="' + i + '" style="--ac-lanes:' + rows[i].lanes + '">' + rows[i].html + '</div>' +
                    '<span class="ac-free">' + (d.free.length
                        ? 'da ' + d.free.map(function (f) { return hhmm(f[0]) + '–' + hhmm(f[1]); }).join(' · ')
                        : 'ganztägig abwesend') + '</span></div>';
            });
            html += '<div class="ac-legend"><span><i class="ac-sw ac-sw-series"></i>Serie</span><span><i class="ac-sw ac-sw-once"></i>einmalig</span>' +
                '<span><i class="ac-sw ac-sw-off"></i>fällt aus / pausiert</span><span><i class="ac-sw ac-sw-zone"></i>keine Spulenwechsel</span></div>';
            if (data.series.length) {
                html += '<div class="ac-chips"><span class="text-body-secondary">Serien:</span>' + data.series.map(function (a, i) {
                    var note = a.valid_until && a.valid_until < data.today ? 'beendet'
                        : a.valid_from && a.valid_from > data.today ? 'ab ' + dayLabel(a.valid_from) : pauseText(a, data.now_iso);
                    return '<button type="button" class="btn btn-sm btn-outline-secondary" data-series="' + i + '"' + (isAdmin ? '' : ' disabled') + '>' +
                        '<strong>' + esc(a.name) + '</strong> ' + esc(daysText(a.days)) + ' ' + esc(a.start) + '–' + esc(a.end) +
                        (note ? ' <span class="badge text-bg-secondary">' + esc(note) + '</span>' : '') + '</button>';
                }).join('') + '</div>';
            }
            body.innerHTML = html;
        }

        // ── Bedienung: ziehen im Leeren = neu, am Block = verschieben, am Rand = Länge ändern, tippen = öffnen ──
        function minuteAt(e) {
            var best = null, dist = Infinity;
            body.querySelectorAll('.ac-track').forEach(function (t) {
                var r = t.getBoundingClientRect();
                var d = e.clientY < r.top ? r.top - e.clientY : e.clientY > r.bottom ? e.clientY - r.bottom : 0;
                if (d < dist) { dist = d; best = [t, r]; }
            });
            var x = Math.min(1, Math.max(0, (e.clientX - best[1].left) / best[1].width));
            return best[0].dataset.day * DAY + x * DAY;
        }
        function range(at) {
            var b = drag.block, a = drag.at, step = Math.round(at / SNAP) * SNAP;
            if (!b) {
                var lo = Math.round(Math.min(a, at) / SNAP) * SNAP;
                return [lo, Math.max(Math.round(Math.max(a, at) / SNAP) * SNAP, lo + SNAP)];
            }
            if (drag.grip === 'from') return [Math.min(step, b.to - SNAP), b.to];
            if (drag.grip === 'to') return [b.from, Math.max(step, b.from + SNAP)];
            var by = Math.round((at - a) / SNAP) * SNAP;
            return [b.from + by, b.to + by];
        }
        function ghost(r) {
            body.querySelectorAll('.ac-ghost').forEach(function (g) { g.remove(); });
            if (!r) return;
            var segs = segments(r[0], r[1]);
            var text = hhmm((r[0] + WEEK) % DAY) + '–' + hhmm((r[1] + WEEK) % DAY);
            segs.forEach(function (s, i) {
                var g = document.createElement('div');
                g.className = 'ac-ghost';
                g.style.cssText = pos(s[1], s[2]);
                if (i === 0) {
                    var t = document.createElement('span');
                    t.textContent = text;
                    if (s[1] > DAY / 2) t.className = 'ac-ghost-end';     // rechts am Rand nach links ausrichten
                    g.appendChild(t);
                }
                body.querySelector('.ac-track[data-day="' + s[0] + '"]').appendChild(g);
            });
        }
        function stop() {
            if (drag && drag.el) drag.el.classList.remove('ac-dragging');
            drag = null;
            ghost(null);
        }
        function iso(min) { return toIso(toMin(data.monday) + min); }

        body.addEventListener('pointerdown', function (e) {
            var track = e.target.closest('.ac-track');
            if (!track || e.button !== 0 || !e.isPrimary) return;
            var el = e.target.closest('[data-block]'), grip = e.target.closest('[data-grip]');
            drag = { at: minuteAt(e), x: e.clientX, y: e.clientY, el: el, moved: false, pointer: e.pointerId,
                     block: el ? data.blocks[el.dataset.block] : null, grip: grip ? grip.dataset.grip : null };
            body.setPointerCapture(e.pointerId);
        });
        body.addEventListener('pointermove', function (e) {
            if (!drag || e.pointerId !== drag.pointer) return;
            if (!drag.moved) {
                if (Math.abs(e.clientX - drag.x) + Math.abs(e.clientY - drag.y) < 6) return;
                if (drag.block && drag.block.skipped) return;
                drag.moved = true;
                if (drag.el) drag.el.classList.add('ac-dragging');
            }
            drag.range = range(minuteAt(e));
            ghost(drag.range);
        });
        body.addEventListener('pointerup', function (e) {
            if (!drag || e.pointerId !== drag.pointer) return;
            var d = drag;
            stop();
            if (d.moved) {
                if (d.block && d.range[0] === d.block.from && d.range[1] === d.block.to) return;
                open({ block: d.block || undefined, from: iso(d.range[0]), until: iso(d.range[1]) });
            } else if (d.block) {
                open({ block: d.block });
            } else {
                var s = Math.floor(d.at / 30) * 30;
                open({ from: iso(s), until: iso(s + 120) });
            }
        });
        body.addEventListener('pointercancel', stop);
        body.addEventListener('keydown', function (e) {
            var el = e.target.closest('[data-block]');
            if (el && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); open({ block: data.blocks[el.dataset.block] }); }
        });
        document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && drag) stop(); });
        root.addEventListener('click', function (e) {
            var chip = e.target.closest('[data-series]');
            if (chip) { open({ series: data.series[chip.dataset.series] }); return; }
            var btn = e.target.closest('[data-ac]');
            if (!btn) return;
            var what = btn.dataset.ac;
            if (!data) { load(null); return; }
            if (what === 'add') {
                // Aktuelle Woche: ab jetzt; sonst Montagvormittag der angezeigten Woche
                open(data.current ? {} : { from: data.monday + 'T08:00', until: data.monday + 'T12:00' });
            } else load(what === 'prev' ? data.prev : what === 'next' ? data.next : null);
        });

        // In einer zugeklappten Karte (Planer) erst beim Aufklappen laden
        var box = root.closest('details'), saved = null;
        if (reloadPage) {
            try { saved = sessionStorage.getItem(KEY); sessionStorage.removeItem(KEY); } catch (e) { /* privater Modus */ }
            if (saved !== null && box) box.open = true;
        }
        if (box && !box.open) box.addEventListener('toggle', function () { if (box.open && !data) load(null); });
        else load(saved || null);
    }

    document.querySelectorAll('[data-absence-calendar]').forEach(Calendar);
    // Knopf „Weg“ / „Abwesenheit eintragen“ in Planer und Handy-Ansicht
    document.addEventListener('click', function (e) {
        if (!e.target.closest('[data-absence-new]')) return;
        e.preventDefault();
        openDialog({ done: function () { location.reload(); } });
    });
})();
