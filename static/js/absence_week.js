// Wochenübersicht der Abwesenheiten (Einstellungen und Planer – dieselbe Darstellung).
// rows: [{name, days: [0..6], start, end (Minuten), paused, nochange}]
(function () {
    var DAYS = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So'];
    // Wochenübersicht: Zeitachse über die ganze Woche (Minuten 0–10080), Abwesenheiten über Mitternacht
    // laufen in den Folgetag; Überlappungen werden zu einem Block zusammengefasst.
    var WEEK = 7 * 1440;
    function hhmm(m) { return ('0' + Math.floor(m / 60)).slice(-2) + ':' + ('0' + (m % 60)).slice(-2); }
    function esc(t) { return String(t).replace(/[&<>"]/g, function (c) { return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; }); }
    function weekIntervals(a) {
        var out = [];
        a.days.forEach(function (d) {
            var s = d * 1440 + a.start, e = d * 1440 + a.end + (a.end <= a.start ? 1440 : 0);
            if (e > WEEK) { out.push([s, WEEK]); out.push([0, e - WEEK]); } else out.push([s, e]);
        });
        return out;
    }
    function drawAbsenceWeek(week, rowsList) {
        var active = [], paused = [], starts = [];
        rowsList.forEach(function (a) {
            if (a.start === null || a.end === null || a.start === a.end) return;
            weekIntervals(a).forEach(function (iv) {
                (a.paused ? paused : active).push([iv[0], iv[1], a.name]);
            });
            if (!a.paused && a.nochange) a.days.forEach(function (d) { starts.push(d * 1440 + a.start); });
        });
        // Aktive zusammenfassen
        active.sort(function (x, y) { return x[0] - y[0]; });
        var blocks = [];
        active.forEach(function (iv) {
            var last = blocks[blocks.length - 1];
            if (last && iv[0] <= last[1]) {
                last[1] = Math.max(last[1], iv[1]);
                if (last[2].indexOf(iv[2]) < 0) last[2].push(iv[2]);
            } else blocks.push([iv[0], iv[1], [iv[2]]]);
        });
        // "Keine Spulenwechsel davor": bis zu 2 h vor Beginn, frühestens ab Ende der vorherigen Abwesenheit
        var zones = [];
        starts.forEach(function (st) {
            if (blocks.some(function (b) { return b[0] < st && b[1] >= st; })) return;   // mitten in einer Abwesenheit
            var zs = st - 120;
            blocks.forEach(function (b) { if (b[1] <= st && b[1] > zs) zs = b[1]; });
            if (zs < 0) { zones.push([WEEK + zs, WEEK]); zs = 0; }
            if (zs < st) zones.push([zs, st]);
        });
        function clip(list, d) {
            var lo = d * 1440, hi = lo + 1440, out = [];
            list.forEach(function (iv) {
                var a = Math.max(iv[0], lo), b = Math.min(iv[1], hi);
                if (b > a) out.push([a - lo, b - lo, iv[2]]);
            });
            return out;
        }
        function pos(a, b) { return 'left:' + (a / 14.4) + '%;width:' + ((b - a) / 14.4) + '%'; }
        var html = '<div class="aw-legend"><span><i class="aw-sw aw-sw-abs"></i>abwesend</span><span><i class="aw-sw aw-sw-free"></i>da</span>' +
            '<span><i class="aw-sw aw-sw-paused"></i>pausiert</span><span><i class="aw-sw aw-sw-zone"></i>keine Spulenwechsel</span></div>';
        html += '<div class="aw-row aw-scale-row"><span></span><div class="aw-scale">' +
            [0, 3, 6, 9, 12, 15, 18, 21, 24].map(function (h) { return '<span style="left:' + (h / 24 * 100) + '%">' + h + '</span>'; }).join('') +
            '</div></div>';
        for (var d = 0; d < 7; d++) {
            var bl = clip(blocks, d), free = [], t = 0;
            bl.forEach(function (b) { if (b[0] > t) free.push([t, b[0]]); t = Math.max(t, b[1]); });
            if (t < 1440) free.push([t, 1440]);
            html += '<div class="aw-row"><span class="aw-day">' + DAYS[d] + '</span><div class="aw-track">';
            clip(paused, d).forEach(function (p) {
                html += '<span class="aw-paused" style="' + pos(p[0], p[1]) + '" title="' + esc(p[2] + ' (pausiert) · ' + hhmm(p[0]) + '–' + hhmm(p[1])) + '"></span>';
            });
            bl.forEach(function (b) {
                var label = b[2].join(' + ');
                html += '<span class="aw-abs" style="' + pos(b[0], b[1]) + '" title="' + esc(label + ' · ' + hhmm(b[0]) + '–' + hhmm(b[1])) + '">' +
                    (b[1] - b[0] >= 150 ? '<span>' + esc(label) + '</span>' : '') + '</span>';
            });
            clip(zones, d).forEach(function (z) {
                html += '<span class="aw-zone" style="' + pos(z[0], z[1]) + '" title="keine Spulenwechsel ' + hhmm(z[0]) + '–' + hhmm(z[1]) + '"></span>';
            });
            html += '</div><span class="aw-free">' + (free.length
                ? 'da ' + free.map(function (f) { return hhmm(f[0]) + '–' + hhmm(f[1]); }).join(' · ')
                : 'ganztägig abwesend') + '</span></div>';
        }
        week.innerHTML = html;
    }
    window.drawAbsenceWeek = drawAbsenceWeek;
    // Planer: fertige Daten aus data-rows
    document.querySelectorAll('[data-absence-week]').forEach(function (el) {
        try { drawAbsenceWeek(el, JSON.parse(el.dataset.absenceWeek)); } catch (e) {}
    });
})();
