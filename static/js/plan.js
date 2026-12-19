/* PrintCostCalc — Druckplanung (Ordneransicht + Planer) */
(function () {
    'use strict';

    function api(url, method, body) {
        return fetch(url, {
            method: method || 'GET',
            headers: body ? { 'Content-Type': 'application/json' } : {},
            body: body ? JSON.stringify(body) : undefined
        }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (data) {
                if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
                return data;
            });
        });
    }

    function esc(s) {
        return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    function message(text, type) {
        var box = document.getElementById('planMessages');
        if (!box) { alert(text); return; }
        box.innerHTML = '<div class="alert alert-' + (type || 'info') + ' alert-dismissible fade show py-2">' +
            esc(text) + '<button type="button" class="btn-close" data-bs-dismiss="alert"></button></div>';
    }

    function reload() { location.reload(); }

    // ── Einmalige Abwesenheit ──
    function localIso(d) {
        var x = new Date(d.getTime() - d.getTimezoneOffset() * 60000);
        return x.toISOString().slice(0, 16);
    }
    function openOnceAbsence() {
        var el = document.getElementById('onceAbsenceModal');
        if (!el) return;
        var from = document.getElementById('onceFrom'), until = document.getElementById('onceUntil');
        var now = new Date();
        now.setSeconds(0, 0);
        now.setMinutes(Math.ceil(now.getMinutes() / 15) * 15);
        from.value = localIso(now);
        until.value = localIso(new Date(now.getTime() + 4 * 3600000));
        bootstrap.Modal.getOrCreateInstance(el).show();
    }
    (function () {
        var form = document.getElementById('onceAbsenceForm');
        if (!form) return;
        form.addEventListener('click', function (e) {
            var h = e.target.closest('[data-once-hours]');
            if (h) {
                var from = document.getElementById('onceFrom').value;
                var start = from ? new Date(from) : new Date();
                document.getElementById('onceUntil').value = localIso(new Date(start.getTime() + (+h.dataset.onceHours) * 3600000));
            }
            var del = e.target.closest('[data-once-delete]');
            if (del) {
                del.disabled = true;
                api('/api/plan/absences/once/' + encodeURIComponent(del.dataset.onceDelete), 'DELETE').then(reload).catch(fail);
            }
        });
        form.addEventListener('submit', function (e) {
            e.preventDefault();
            api('/api/plan/absences/once', 'POST', {
                name: document.getElementById('onceName').value,
                from: document.getElementById('onceFrom').value,
                until: document.getElementById('onceUntil').value,
                no_change_before: document.getElementById('onceNoChange').checked
            }).then(reload).catch(function (err) { alert(err.message || err); });
        });
    })();

    // ── Nicht zuordenbaren Druck einer Plate zuordnen ──
    function openEventAssign(id) {
        openAssign('/api/plan/events/' + id + '/candidates', '/api/plan/events/' + id + '/assign');
    }

    function openAssign(candidatesUrl, assignUrl) {
        var el = document.getElementById('eventAssignModal');
        if (!el) return;
        var list = document.getElementById('eventAssignList');
        var filter = document.getElementById('eventAssignFilter');
        list.innerHTML = '<div class="text-center py-4"><div class="spinner-border text-secondary"></div></div>';
        filter.value = '';
        bootstrap.Modal.getOrCreateInstance(el).show();
        api(candidatesUrl).then(function (data) {
            document.getElementById('eventAssignTitle').textContent = '„' + data.event.name + '“ zuordnen';
            if (!data.plates.length) {
                list.innerHTML = '<div class="text-body-secondary small">Keine offenen Plates.</div>';
                return;
            }
            list.innerHTML = data.plates.map(function (p) {
                var badges = (p.close ? ' <span class="badge text-bg-success">Dauer passt</span>' : '') +
                    (p.printing ? ' <span class="badge text-bg-primary">druckt</span>' : '') +
                    (p.in_plan ? '' : ' <span class="badge text-bg-secondary">nicht im Plan</span>');
                return '<button type="button" class="list-group-item list-group-item-action d-flex align-items-center gap-2" data-plate="' + p.id +
                    '" data-search="' + esc((p.label + ' ' + p.project).toLowerCase()) + '">' +
                    (p.preview ? '<img src="' + esc(p.preview) + '" alt="" width="36" height="36" class="rounded flex-shrink-0" loading="lazy">' :
                        '<span class="flex-shrink-0" style="width:36px"></span>') +
                    '<span class="flex-grow-1 text-break"><span class="d-block">' + esc(p.label) + badges + '</span>' +
                    '<span class="small text-body-secondary">' + esc(p.duration) + (p.project ? ' · ' + esc(p.project) : '') + '</span></span></button>';
            }).join('');
        }).catch(function (err) { list.innerHTML = ''; fail(err); });
        list.onclick = function (e) {
            var b = e.target.closest('[data-plate]');
            if (!b) return;
            list.querySelectorAll('[data-plate]').forEach(function (x) { x.disabled = true; });
            api(assignUrl, 'POST', { plate_id: parseInt(b.dataset.plate, 10) }).then(reload).catch(function (err) {
                list.querySelectorAll('[data-plate]').forEach(function (x) { x.disabled = false; });
                fail(err);
            });
        };
        filter.oninput = function () {
            var q = filter.value.trim().toLowerCase();
            list.querySelectorAll('[data-plate]').forEach(function (x) {
                x.classList.toggle('d-none', !!q && x.dataset.search.indexOf(q) < 0);
            });
        };
    }

    function fail(err) { message('Fehler: ' + (err.message || err), 'danger'); }

    function dot(colors, size) {
        size = size || 16;
        colors = (colors || []).filter(Boolean);
        var style = 'width:' + size + 'px;height:' + size + 'px;';
        if (colors.length > 1) {
            var parts = colors.map(function (c, i) {
                return '#' + c + ' ' + (i * 100 / colors.length) + '% ' + ((i + 1) * 100 / colors.length) + '%';
            });
            style += 'background:conic-gradient(' + parts.join(',') + ')';
        } else if (colors.length === 1) {
            style += 'background:#' + colors[0];
        } else {
            return '<span class="plan-dot plan-dot-empty" style="' + style + '"></span>';
        }
        return '<span class="plan-dot" style="' + style + '"></span>';
    }

    function fmtG(v) { return (v === null || v === undefined) ? '–' : (Math.round(v * 10) / 10) + ' g'; }

    // ── Allgemeine Aktionen (data-action) ───────────────────────────────
    var projectModalEl = document.getElementById('projectModal');
    var projectModal = projectModalEl ? new bootstrap.Modal(projectModalEl) : null;

    document.addEventListener('click', function (e) {
        var el = e.target.closest('[data-action]');
        if (!el) return;
        var a = el.getAttribute('data-action');
        var d = el.dataset;
        switch (a) {
            case 'sync':
                el.disabled = true;
                message('Hole Dateien vom Drucker …', 'info');
                pccSync().then(function (res) {
                    var type = { ok: 'success', error: 'danger', pending: 'info', 'no-worker': 'warning' }[res.state];
                    message(res.state === 'ok' ? 'Sync fertig: ' + res.message + '.' : res.message, type);
                    if (res.state === 'ok') setTimeout(reload, 2500);
                }).catch(function (e) {
                    message(e.message || 'Sync fehlgeschlagen.', 'danger');
                }).then(function () { el.disabled = false; });
                break;
            case 'project-new':
                openProject(null);
                break;
            case 'project-edit':
                openProject(JSON.parse(d.project));
                break;
            case 'project-move':
                api('/api/plan/projects/' + d.id, 'PATCH', { move: d.dir }).then(reload).catch(fail);
                break;
            case 'project-archive':
                api('/api/plan/projects/' + d.id, 'PATCH', { archived: d.value === 'true' }).then(reload).catch(fail);
                break;
            case 'project-delete':
                if (confirm('Projekt „' + d.name + '“ löschen? Die Dateien landen in „Unsortiert“.')) {
                    api('/api/plan/projects/' + d.id, 'DELETE').then(function () { location.href = '/plan'; }).catch(fail);
                }
                break;
            case 'file-move':
                api('/api/plan/files/move', 'POST', { file_ids: [d.fileId], project_id: d.projectId || null }).then(reload).catch(fail);
                break;
            case 'file-priority':
                api('/api/plan/files/' + d.fileId, 'PATCH', { priority: d.value || null }).then(reload).catch(fail);
                break;
            case 'file-archive':
                api('/api/plan/files/' + d.fileId, 'PATCH', { archived: d.value === 'true' }).then(reload).catch(fail);
                break;
            case 'file-reparse':
                api('/api/plan/files/' + d.fileId + '/reparse', 'POST').then(function (r) {
                    message(r.message, 'success'); setTimeout(reload, 8000);
                }).catch(fail);
                break;
            case 'file-rematch':
                api('/api/plan/files/' + d.fileId + '/rematch', 'POST', {}).then(reload).catch(fail);
                break;
            case 'plate-status':
                var body = { status: d.value };
                if (d.amsAfter) body.ams_after = JSON.parse(d.amsAfter);
                if (d.confirm && !confirm(d.confirm)) break;
                el.disabled = true;
                api('/api/plan/plates/' + d.plateId, 'PATCH', body).then(reload).catch(function (err) {
                    el.disabled = false; fail(err);
                });
                break;
            case 'queue':
                queueAction(d.queueAction, el);
                break;
            case 'once-absence':
                e.preventDefault();
                openOnceAbsence();
                break;
            case 'present-now':
                // „Bin da“: laufende Abwesenheiten kurz aussetzen (jetzt umrüsten/starten), danach gelten sie wieder
                el.disabled = true;
                api('/api/plan/absences/present', 'POST', {}).then(reload).catch(function (err) {
                    el.disabled = false; fail(err);
                });
                break;
            case 'event-assign':
                openEventAssign(d.id);
                break;
            case 'plan-recalc':
                if (d.confirm && !confirm(d.confirm)) break;
                el.disabled = true;
                api('/api/plan/recalc', 'POST', {}).then(reload).catch(function (err) { el.disabled = false; fail(err); });
                break;
            case 'job-reassign':
                openAssign('/api/plan/job/candidates', '/api/plan/job/assign');
                break;
            case 'event-dismiss':
                api('/api/plan/events/dismiss', 'POST', d.id ? { id: parseInt(d.id, 10) } : {}).then(reload).catch(fail);
                break;
            case 'plate-edit':
                openPlateEdit(JSON.parse(d.plate));
                break;
            case 'plate-count':
                if (d.confirm && !confirm(d.confirm)) break;
                el.disabled = true;
                api('/api/plan/plates/' + d.plateId + '/counts', 'POST', { action: d.value }).then(reload).catch(function (err) {
                    el.disabled = false; fail(err);
                });
                break;
            case 'ams-edit':
                openAms();
                break;
            case 'ams-assign':
                if (amsAssignModal) Promise.resolve(amsStale ? refreshAms() : null).then(function () { amsAssignModal.show(); });
                break;
            case 'ams-from-mqtt':
                api('/api/plan/ams/from-mqtt', 'POST', {}).then(function () {
                    return api('/api/plan/ams', 'POST', { source: 'manuell' });
                }).then(reload).catch(fail);
                break;
            case 'ams-source':
                api('/api/plan/ams', 'POST', { source: d.value }).then(reload).catch(fail);
                break;
        }
    });

    function openProject(p) {
        var f = document.getElementById('projectForm');
        f.elements.id.value = p ? p.id : '';
        f.elements.name.value = p ? p.name : '';
        f.elements.description.value = p ? p.description : '';
        f.elements.priority.value = p ? p.priority : 'normal';
        document.getElementById('projectModalTitle').textContent = p ? 'Projekt bearbeiten' : 'Neues Projekt';
        projectModal.show();
    }

    var projectForm = document.getElementById('projectForm');
    if (projectForm) {
        projectForm.addEventListener('submit', function (e) {
            e.preventDefault();
            var f = projectForm.elements;
            var body = { name: f.name.value, description: f.description.value, priority: f.priority.value };
            var req = f.id.value ? api('/api/plan/projects/' + f.id.value, 'PATCH', body)
                : api('/api/plan/projects', 'POST', body);
            req.then(function (r) {
                if (!f.id.value && r.id) location.href = '/plan?p=' + r.id + '&filter=alle';
                else reload();
            }).catch(fail);
        });
    }

    // ── Suche in der Ordneransicht ──────────────────────────────────────
    var search = document.getElementById('planSearch');
    if (search) {
        search.addEventListener('input', function () {
            var q = search.value.toLowerCase().trim();
            var shown = 0;
            document.querySelectorAll('.plan-card-col').forEach(function (c) {
                var ok = !q || c.dataset.search.indexOf(q) !== -1;
                c.style.display = ok ? '' : 'none';
                if (ok) shown++;
            });
            var nr = document.getElementById('planNoResults');
            if (nr) nr.classList.toggle('d-none', shown > 0);
        });
    }

    // ── Drag & Drop: Datei → Projekt ────────────────────────────────────
    document.querySelectorAll('.plan-card[draggable]').forEach(function (card) {
        card.addEventListener('dragstart', function (e) {
            e.dataTransfer.setData('text/plain', 'file:' + card.dataset.fileId);
            e.dataTransfer.effectAllowed = 'move';
            card.classList.add('dragging');
        });
        card.addEventListener('dragend', function () { card.classList.remove('dragging'); });
    });
    document.querySelectorAll('[data-drop-project]').forEach(function (target) {
        target.addEventListener('dragover', function (e) {
            e.preventDefault();
            target.classList.add('plan-drop-hover');
        });
        target.addEventListener('dragleave', function () { target.classList.remove('plan-drop-hover'); });
        target.addEventListener('drop', function (e) {
            e.preventDefault();
            target.classList.remove('plan-drop-hover');
            var data = e.dataTransfer.getData('text/plain');
            if (data.indexOf('file:') !== 0) return;
            api('/api/plan/files/move', 'POST', {
                file_ids: [data.slice(5)], project_id: target.dataset.dropProject || null
            }).then(reload).catch(fail);
        });
    });

    // ── Zuordnungsdialog ────────────────────────────────────────────────
    var filModalEl = document.getElementById('filamentModal');
    var filModal = filModalEl ? new bootstrap.Modal(filModalEl) : null;
    var currentFil = null;
    var chosenSpool = null;
    var currentSpool = null;
    var refillChanged = false;

    document.addEventListener('click', function (e) {
        var chip = e.target.closest('[data-filament-id]');
        if (!chip || !filModal) return;
        openFilament(chip.dataset.filamentId);
    });

    function snapshotTable(d) {
        var a = d.snapshot_assign, s = d.snapshot_start, l = d.live;
        if (!a && !s && !l) return '';
        var rows = [
            ['Ort', 'location'], ['Filament', 'filament_name'], ['Hersteller', 'vendor'], ['Material', 'material'],
            ['Farbe', 'color_hex'], ['Rest', 'remaining_weight'], ['Verbraucht', 'used_weight'],
            ['Anfangsgewicht', 'initial_weight'], ['Zeitpunkt', 'at']
        ];
        var html = '<h6 class="mt-3">Spoolman: Momentaufnahme ↔ Live</h6><div class="table-responsive"><table class="table table-sm small mb-0"><thead><tr><th></th>' +
            '<th>Bei Zuordnung</th><th>Bei Druckstart</th><th>Live</th></tr></thead><tbody>';
        rows.forEach(function (r) {
            var key = r[1];
            var vals = [a, s, l].map(function (x) { return x ? x[key] : null; });
            var base = vals[0] !== null && vals[0] !== undefined ? vals[0] : vals[1];
            var diff = key !== 'at' && l && base !== null && base !== undefined && String(base) !== String(vals[2]);
            html += '<tr class="' + (diff ? 'table-warning' : '') + '"><th class="fw-normal text-body-secondary">' + r[0] + '</th>';
            vals.forEach(function (v) {
                var shown = v === null || v === undefined || v === '' ? '–' : v;
                if (key === 'color_hex' && v) shown = dot([v], 14) + ' #' + esc(v);
                else if (/weight/.test(key) && typeof v === 'number') shown = fmtG(v);
                else shown = esc(shown);
                html += '<td>' + shown + '</td>';
            });
            html += '</tr>';
        });
        return html + '</tbody></table></div>' +
            '<div class="form-text">Abweichungen zwischen Momentaufnahme und Live-Wert sind gelb hinterlegt.</div>';
    }

    var currentReels = null;

    function searchText(s) {
        return [s.location, s.location ? 'ort' + s.location : '', '#' + s.id, s.name, s.vendor, s.material,
                s.color_name, s.refill === true ? 'refill' : '', s.refill === false ? 'spule' : '']
            .join(' ').toLowerCase().replace(/[(),·]/g, ' ').replace(/\s+/g, ' ').trim();
    }

    function refillBadge(s) {
        if (s.refill === true) {
            return ' <span class="badge ' + (s.needs_reel ? 'text-bg-warning' : 'text-bg-info') + '" title="' +
                (s.needs_reel ? 'Refill ohne Nummer – braucht beim Auspacken eine freie Leerspule' : 'Refill (sitzt auf einer Leerspule)') +
                '"><i class="bi bi-recycle"></i> Refill' + (s.needs_reel ? ' · braucht Leerspule' : '') + '</span>';
        }
        if (s.refill === false) return ' <span class="badge bg-body-secondary text-body border">mit Spule</span>';
        return '';
    }

    function reelInfo(reels) {
        var parts = [];
        Object.keys(reels).forEach(function (t) {
            var r = reels[t];
            if (!r.free.length && !r.needed.length) return;
            parts.push('<span class="' + (r.ok ? '' : 'text-danger fw-semibold') + '">' + esc(r.label) + ': ' + r.free.length + ' frei' +
                (r.free.length ? ' (Nr. ' + r.free.join(', ') + ')' : '') +
                (r.needed.length ? ', ' + r.needed.length + ' für zugeordnete Refills reserviert' : '') + '</span>');
        });
        if (!parts.length) return '';
        return '<div class="small text-body-secondary mb-3"><i class="bi bi-recycle"></i> Leerspulen – ' + parts.join(' · ') + '</div>';
    }

    function reelPickInfo(btn) {
        var box = document.getElementById('reelPickInfo');
        if (!box) return;
        var type = btn ? btn.dataset.needsReel : '';
        if (!type || !currentReels || !currentReels[type]) { box.innerHTML = ''; return; }
        var r = currentReels[type];
        var need = r.needed.length + (r.needed.indexOf(parseInt(btn.dataset.pickSpool, 10)) === -1 ? 1 : 0);
        box.innerHTML = need <= r.free.length
            ? '<span class="text-success"><i class="bi bi-check-circle"></i> Refill ohne Nummer – passende ' + esc(r.label) +
              '-Leerspule ist frei (' + r.free.length + ' frei, ' + need + ' gebraucht).</span>'
            : '<span class="text-danger"><i class="bi bi-exclamation-triangle-fill"></i> Refill ohne Nummer – nicht genug ' + esc(r.label) +
              '-Leerspulen: ' + r.free.length + ' frei, ' + need + ' gebraucht.</span>';
    }

    function openFilament(id) {
        currentFil = id;
        chosenSpool = null;
        document.getElementById('filamentSave').disabled = true;
        var body = document.getElementById('filamentModalBody');
        body.innerHTML = '<div class="text-center py-4"><div class="spinner-border text-secondary"></div></div>';
        filModal.show();
        api('/api/plan/filaments/' + id).then(function (d) {
            var html = '';
            if (d.spoolman_error) html += '<div class="alert alert-warning py-2 small">' + esc(d.spoolman_error) + '</div>';
            html += '<div class="d-flex gap-3 align-items-center mb-3">' + dot(d.color ? [d.color] : [], 32) +
                '<div><div class="fw-medium">' + esc(d.file) + ' · Plate ' + d.plate_index + ' · Filament ' + d.slicer_id + '</div>' +
                '<div class="small text-body-secondary">' + esc(d.material) + ' · ' + esc(d.color_name) + ' (#' + esc(d.color) + ') · ' +
                fmtG(d.used_g) + (d.tray_info_idx ? ' · ' + esc(d.tray_info_idx) : '') + '</div>' +
                '<div class="small">Status: <strong>' + esc(d.match_label) + '</strong>' +
                (d.location ? ' · Ort ' + esc(d.location) : '') + (d.delta_e !== null && d.delta_e !== undefined ? ' · ΔE ' + d.delta_e : '') + '</div></div></div>';
            if (d.match_state === 'auto_unsicher') {
                html += '<div class="alert alert-warning py-2 small"><i class="bi bi-exclamation-triangle-fill"></i> ' +
                    'Die automatische Zuordnung ist unsicher (Farbabstand über ' + d.sure + '). Bitte prüfen.</div>';
            }
            if (d.spool_gone) {
                html += '<div class="alert alert-warning py-2 small"><i class="bi bi-archive"></i> Die zugeordnete Spule ist in Spoolman ' +
                    'archiviert oder gelöscht und konnte nicht automatisch ersetzt werden – bitte neu zuordnen.</div>';
            }
            if (d.siblings && d.siblings.length) {
                html += '<div class="alert alert-secondary py-2 small"><i class="bi bi-info-circle"></i> Dieselbe Spule nutzt auch ' +
                    d.siblings.map(function (o) { return 'Filament ' + o.slicer_id + ' (' + dot([o.color], 12) + ' #' + esc(o.color) + ', ' + fmtG(o.used_g) + ')'; }).join(', ') +
                    '. Der Slicer hat dafür mehrere Farbslots angelegt, gedruckt wird alles von einer Spule.</div>';
            }
            if (d.reels) html += reelInfo(d.reels);
            if (d.suggestions && d.suggestions.length) {
                html += '<h6>Vorschläge</h6><div class="d-flex flex-wrap gap-2 mb-3">';
                d.suggestions.forEach(function (s) {
                    html += '<button type="button" class="btn btn-sm btn-outline-primary" data-pick-spool="' + s.spool_id + '">' +
                        dot(s.colors || [], 14) + ' Ort ' + esc(s.location || '–') + ' · ' + esc(s.name || ('#' + s.spool_id)) +
                        ' · ΔE ' + s.delta_e + ' · ' + fmtG(s.remaining) + refillBadge(s) + '</button>';
                });
                html += '</div>';
            }
            var others = d.spools.filter(function (s) { return !s.material_ok; }).length;
            html += '<div class="d-flex justify-content-between align-items-center"><h6 class="mb-0">Spule wählen</h6>' +
                (others ? '<div class="form-check form-switch small mb-0"><input class="form-check-input" type="checkbox" id="spoolAllMaterials">' +
                    '<label class="form-check-label" for="spoolAllMaterials">andere Materialien (' + others + ')</label></div>' : '') +
                '</div><input type="search" class="form-control form-control-sm my-2" id="spoolFilter" placeholder="Ort, Name, Material…">' +
                '<div class="list-group" id="spoolList" style="max-height: 40vh; overflow-y: auto">';
            d.spools.forEach(function (s) {
                var txt = searchText(s);
                html += '<button type="button" class="list-group-item list-group-item-action plan-spool-option d-flex align-items-center gap-2 ' +
                    (s.id === d.spool_id ? 'active' : '') + (s.material_ok ? '' : ' text-body-secondary d-none') +
                    '" data-pick-spool="' + s.id + '" data-text="' + esc(txt) + '" data-material-ok="' + (s.material_ok ? 1 : 0) +
                    '" data-needs-reel="' + (s.needs_reel ? s.reel_type : '') + '">' + dot(s.colors, 16) +
                    '<span class="badge text-bg-secondary">' + esc(s.location || '–') + '</span>' +
                    '<span class="flex-grow-1 text-truncate">' + esc(s.name) + ' <small class="text-body-secondary">' + esc(s.material) + '</small>' +
                    refillBadge(s) + '</span>' +
                    '<small class="text-nowrap">' + fmtG(s.remaining) + '</small>' +
                    (s.delta_e !== null ? '<small class="text-nowrap text-body-secondary">ΔE ' + s.delta_e + '</small>' : '') +
                    '</button>';
            });
            html += '</div><div id="reelPickInfo" class="small mt-2"></div>';
            if (d.refill_for) {
                var rf = d.refill_for;
                html += '<h6 class="mt-3 mb-1">Nachfüllspule für ' + esc(rf.label) + '</h6>' +
                    '<div class="form-text mt-0 mb-1">Gilt für alle Drucke mit dieser Spule: Reicht sie nicht, kommt die Nachfüllspule im ' +
                    'betroffenen Druck mit ins AMS (Auto-Nachfüllen) – so wird die Spule aufgebraucht. Danach plant der Planer nur noch mit der neuen. ' +
                    'Festgelegt kommt sie schon dazu, wenn es knapp wird (Puffer ' + (rf.buffer != null ? rf.buffer : 30) + ' g, Einstellungen) – „automatisch“ plant genau nach Waage.</div>' +
                    '<select class="form-select form-select-sm" id="refillSpool" data-spool-id="' + rf.spool_id + '">' +
                    '<option value="">automatisch (passende Spule suchen)</option>' +
                    rf.candidates.map(function (c) {
                        return '<option value="' + c.id + '"' + (c.id === rf.current ? ' selected' : '') + '>' +
                            esc(c.label + ' · ' + fmtG(c.remaining)) + '</option>';
                    }).join('') + '</select><div class="small mt-1" id="refillSaved"></div>';
            }
            if (!d.spools.length) html += '<div class="text-body-secondary small">Keine Spulen aus Spoolman verfügbar.</div>';
            html += snapshotTable(d);
            body.innerHTML = html;
            currentReels = d.reels;
            var filter = document.getElementById('spoolFilter');
            var all = document.getElementById('spoolAllMaterials');
            function applyFilter() {
                var words = filter.value.toLowerCase().split(/\s+/).filter(Boolean);
                var showAll = (all && all.checked) || words.length > 0;
                document.querySelectorAll('#spoolList [data-text]').forEach(function (b) {
                    var tokens = b.dataset.text.split(' ');
                    // Jedes Suchwort muss am Anfang eines Wortes stehen: "29" findet Ort 29, nicht 1290 g
                    var ok = words.every(function (w) {
                        return tokens.some(function (t) { return t.indexOf(w) === 0; });
                    }) && (showAll || b.dataset.materialOk === '1');
                    b.classList.toggle('d-none', !ok);
                });
            }
            filter.addEventListener('input', applyFilter);
            if (all) all.addEventListener('change', applyFilter);
            currentSpool = d.spool_id;
            var refill = document.getElementById('refillSpool');
            if (refill) refill.addEventListener('change', function () {
                api('/api/plan/replacement', 'POST', {
                    spool_id: parseInt(refill.dataset.spoolId, 10),
                    replacement_id: refill.value ? parseInt(refill.value, 10) : null
                }).then(function () {
                    refillChanged = true;
                    document.getElementById('refillSaved').innerHTML = '<span class="text-success"><i class="bi bi-check-circle"></i> gespeichert</span>';
                }).catch(fail);
            });
        }).catch(function (err) {
            body.innerHTML = '<div class="alert alert-danger">' + esc(err.message) + '</div>';
        });
    }

    if (filModalEl) {
        // Nachfüllspule geändert → Seite nach dem Schließen neu laden (Plan rechnet neu)
        filModalEl.addEventListener('hidden.bs.modal', function () { if (refillChanged) reload(); });
        filModalEl.addEventListener('click', function (e) {
            var b = e.target.closest('[data-pick-spool]');
            if (!b) return;
            chosenSpool = b.dataset.pickSpool;
            filModalEl.querySelectorAll('.plan-spool-option').forEach(function (o) {
                o.classList.toggle('active', o.dataset.pickSpool === chosenSpool);
            });
            reelPickInfo(filModalEl.querySelector('.plan-spool-option[data-pick-spool="' + chosenSpool + '"]'));
            document.getElementById('filamentSave').disabled = false;
        });
        document.getElementById('filamentSave').addEventListener('click', function () {
            if (!chosenSpool) return;
            api('/api/plan/filaments/' + currentFil + '/assign', 'POST', { spool_id: parseInt(chosenSpool, 10) })
                .then(reload).catch(fail);
        });
        document.getElementById('filamentUnassign').addEventListener('click', function () {
            api('/api/plan/filaments/' + currentFil + '/assign', 'POST', { spool_id: null }).then(reload).catch(fail);
        });
    }

    // ── Planer ──────────────────────────────────────────────────────────
    function checkedIds(container) {
        return Array.prototype.map.call(
            document.querySelectorAll(container + ' input[type=checkbox][data-plate-id]:checked'),
            function (c) { return parseInt(c.dataset.plateId, 10); });
    }

    function checkedEntryIds() {
        return Array.prototype.map.call(
            document.querySelectorAll('#queueList input[type=checkbox][data-entry-id]:checked'),
            function (c) { return parseInt(c.dataset.entryId, 10); });
    }

    function queueAction(action, el) {
        var body = { action: action };
        var entry = el.dataset.entryId ? parseInt(el.dataset.entryId, 10) : null;
        if (action === 'add') body.plate_ids = checkedIds('#availList');
        if (action === 'remove') body.entry_ids = checkedEntryIds();
        if (action === 'add_project') body.project_id = el.dataset.projectId;
        if (action === 'add_plate') { body.action = 'add'; body.plate_ids = [parseInt(el.dataset.plateId, 10)]; }
        if (action === 'remove_entry') { body.action = 'remove'; body.entry_ids = [entry]; }
        if (action === 'pin') {
            body.entry_id = entry;
            var pos = el.dataset.positionFrom ? document.querySelector(el.dataset.positionFrom).value : el.dataset.position;
            body.position = pos ? Math.max(1, parseInt(pos, 10) - parseInt(el.dataset.positionOffset || '0', 10)) : null;
        }
        if (action === 'pin_move') { body.entry_id = entry; body.dir = el.dataset.dir; }
        if (action === 'skip' || action === 'unskip') body.entry_id = entry;
        if ((body.action === 'add' && !body.plate_ids.length) || (body.action === 'remove' && !body.entry_ids.length)) {
            message('Bitte zuerst Plates auswählen.', 'warning');
            return;
        }
        if (el.dataset.confirm && !confirm(el.dataset.confirm)) return;
        el.disabled = true;
        api('/api/plan/queue', 'POST', body).then(function () {
            if (el.dataset.thenScroll) sessionStorage.setItem('pcc-scroll-top', '1');
            reload();
        }).catch(function (err) { el.disabled = false; fail(err); });
    }

    // Alle auswählen + Knöpfe nur aktiv, wenn etwas ausgewählt ist
    function updateSelectionButtons() {
        document.querySelectorAll('[data-needs-selection]').forEach(function (b) {
            b.disabled = !document.querySelector(b.dataset.needsSelection + ' input[type=checkbox][data-plate-id]:checked, ' +
                b.dataset.needsSelection + ' input[type=checkbox][data-entry-id]:checked');
        });
    }
    document.querySelectorAll('[data-check-all]').forEach(function (c) {
        c.addEventListener('change', function () {
            document.querySelectorAll(c.dataset.checkAll + ' input[type=checkbox]').forEach(function (x) {
                var row = x.closest('.plan-row');
                if (!row || row.style.display !== 'none') x.checked = c.checked;
            });
            updateSelectionButtons();
        });
    });
    document.addEventListener('change', function (e) {
        if (e.target.matches('#availList input[type=checkbox], #queueList input[type=checkbox]')) updateSelectionButtons();
    });

    // Wechselspule festlegen
    document.querySelectorAll('[data-replacement-for]').forEach(function (sel) {
        sel.addEventListener('change', function () {
            api('/api/plan/replacement', 'POST', {
                spool_id: parseInt(sel.dataset.replacementFor, 10),
                replacement_id: sel.value ? parseInt(sel.value, 10) : null
            }).then(reload).catch(fail);
        });
    });

    // Drag & Drop zwischen "Verfügbar" und "Im Plan"
    document.querySelectorAll('.plan-row[draggable]').forEach(function (row) {
        row.addEventListener('dragstart', function (e) {
            e.dataTransfer.setData('text/plain', 'plate:' + (row.dataset.plateId || row.dataset.entryId) + ':' + row.dataset.side);
            row.classList.add('dragging');
        });
        row.addEventListener('dragend', function () { row.classList.remove('dragging'); });
    });
    document.querySelectorAll('[data-drop-side]').forEach(function (zone) {
        zone.addEventListener('dragover', function (e) { e.preventDefault(); zone.classList.add('plan-drop-hover'); });
        zone.addEventListener('dragleave', function () { zone.classList.remove('plan-drop-hover'); });
        zone.addEventListener('drop', function (e) {
            e.preventDefault();
            zone.classList.remove('plan-drop-hover');
            var parts = e.dataTransfer.getData('text/plain').split(':');
            if (parts[0] !== 'plate' || parts[2] === zone.dataset.dropSide) return;
            var id = parseInt(parts[1], 10);
            var body = zone.dataset.dropSide === 'plan' ? { action: 'add', plate_ids: [id] } : { action: 'remove', entry_ids: [id] };
            api('/api/plan/queue', 'POST', body).then(reload).catch(fail);
        });
    });

    // Suche/Filter links
    var availSearch = document.getElementById('availSearch');
    var availFilter = document.getElementById('availFilter');
    function filterAvail() {
        var q = availSearch ? availSearch.value.toLowerCase() : '';
        var f = availFilter ? availFilter.value : '';
        document.querySelectorAll('#availList .plan-row').forEach(function (r) {
            var ok = (!q || r.dataset.search.indexOf(q) !== -1) &&
                (!f || (f === 'unsicher' ? r.dataset.unsure === '1' : r.dataset.prio === f));
            r.style.display = ok ? '' : 'none';
        });
    }
    if (availSearch) availSearch.addEventListener('input', filterAvail);
    if (availFilter) availFilter.addEventListener('change', filterAvail);

    // Alle in einer Gruppe auswählen
    document.querySelectorAll('[data-check-group]').forEach(function (c) {
        c.addEventListener('change', function () {
            document.querySelectorAll('[data-group="' + c.dataset.checkGroup + '"] input[type=checkbox][data-plate-id]')
                .forEach(function (x) { if (x.closest('.plan-row').style.display !== 'none') x.checked = c.checked; });
            updateSelectionButtons();
        });
    });

    // Mobile Reiter (statt zwei Spalten)
    document.querySelectorAll('[data-mobile-tab]').forEach(function (tab) {
        tab.addEventListener('click', function (e) {
            e.preventDefault();
            document.querySelectorAll('[data-mobile-tab]').forEach(function (t) { t.classList.toggle('active', t === tab); });
            document.querySelectorAll('.plan-tab-pane').forEach(function (p) {
                p.classList.toggle('show-mobile', p.dataset.pane === tab.dataset.mobileTab);
            });
            try { sessionStorage.setItem('pcc-plan-tab', tab.dataset.mobileTab); } catch (err) {}
        });
    });
    try {
        var savedTab = sessionStorage.getItem('pcc-plan-tab');
        var t = savedTab && document.querySelector('[data-mobile-tab="' + savedTab + '"]');
        if (t) t.click();
    } catch (err) {}

    // AMS-Slots (MQTT) Spulen zuordnen
    var amsAssignEl = document.getElementById('amsAssignModal');
    var amsAssignModal = amsAssignEl ? new bootstrap.Modal(amsAssignEl) : null;
    var amsAssignForm = document.getElementById('amsAssignForm');
    if (amsAssignForm) {
        amsAssignForm.addEventListener('submit', function (e) {
            e.preventDefault();
            var slots = Array.prototype.map.call(amsAssignForm.querySelectorAll('[data-ams-slot]'), function (s) {
                return { slot: parseInt(s.dataset.amsSlot, 10), spool_id: s.value ? parseInt(s.value, 10) : null };
            });
            api('/api/plan/ams/assign', 'POST', { slots: slots }).then(reload).catch(fail);
        });
    }

    // AMS manuell setzen
    var amsModalEl = document.getElementById('amsModal');
    var amsModal = amsModalEl ? new bootstrap.Modal(amsModalEl) : null;
    function openAms() { if (amsModal) amsModal.show(); }
    var amsForm = document.getElementById('amsForm');
    if (amsForm) {
        // Spule gewählt → Material/Farbe sofort aus Spoolman; "leer" → Felder leeren und sperren
        amsForm.querySelectorAll('.ams-slot-row').forEach(function (row) {
            var i = row.dataset.slot;
            var st = amsForm.elements['state_' + i], sp = amsForm.elements['spool_' + i];
            var mat = amsForm.elements['material_' + i], col = amsForm.elements['color_' + i];
            function setEmpty(empty) {
                row.classList.toggle('ams-slot-empty', empty);
                [mat, col].forEach(function (x) { x.disabled = empty; });
                if (empty) { sp.value = ''; mat.value = ''; col.value = '#888888'; }
            }
            st.addEventListener('change', function () { setEmpty(st.value === 'leer'); });
            sp.addEventListener('change', function () {
                var o = sp.selectedOptions[0];
                if (!sp.value || !o) return;
                st.value = 'belegt';
                setEmpty(false);
                mat.value = o.dataset.material || '';
                if (o.dataset.color) col.value = '#' + o.dataset.color;
            });
        });
        amsForm.addEventListener('submit', function (e) {
            e.preventDefault();
            var slots = [];
            for (var i = 0; i < 4; i++) {
                var g = function (n) { var el = amsForm.elements[n + '_' + i]; return el ? el.value : ''; };
                slots.push({ slot: i, state: g('state'), material: g('material'), color: g('color'),
                             spool_id: g('spool') ? parseInt(g('spool'), 10) : null });
            }
            api('/api/plan/ams', 'POST', { slots: slots, source: 'manuell' }).then(reload).catch(fail);
        });
    }

    // Plate-Details: Anzahl, gedruckt, Kommentar
    var plateModalEl = document.getElementById('plateModal');
    var plateModal = plateModalEl ? new bootstrap.Modal(plateModalEl) : null;
    function openPlateEdit(p) {
        if (!plateModal) return;
        var f = document.getElementById('plateForm');
        f.elements.id.value = p.id;
        f.elements.quantity.value = p.quantity;
        f.elements.printed.value = p.printed;
        f.elements.note.value = p.note || '';
        document.getElementById('plateModalTitle').textContent = p.label;
        document.getElementById('plateScrapInfo').textContent = p.scrap ? p.scrap + '× Ausschuss bisher' : '';
        plateModal.show();
    }
    var plateForm = document.getElementById('plateForm');
    if (plateForm) {
        plateForm.addEventListener('submit', function (e) {
            e.preventDefault();
            var f = plateForm.elements;
            api('/api/plan/plates/' + f.id.value + '/counts', 'POST', {
                quantity: parseInt(f.quantity.value, 10) || 1, printed: parseInt(f.printed.value, 10) || 0, note: f.note.value
            }).then(reload).catch(fail);
        });
        plateForm.querySelectorAll('[data-plate-form-action]').forEach(function (b) {
            b.addEventListener('click', function () {
                api('/api/plan/plates/' + plateForm.elements.id.value + '/counts', 'POST', { action: b.dataset.plateFormAction })
                    .then(reload).catch(fail);
            });
        });
    }

    // Handy-Ansicht: Haken werden auf dem Server gespeichert (für alle Browser gleich)
    function saveCheck(kind, keys, checked, box) {
        return api('/api/plan/checks', 'POST', { kind: kind, keys: keys, checked: checked }).catch(function (err) {
            if (box) box.checked = !checked;
            fail(err);
        });
    }
    // Einmalig: früher nur im Browser gespeicherte Haken übernehmen
    function adoptLocal(selector, attr, prefix, kind) {
        var keys = [];
        document.querySelectorAll(selector).forEach(function (c) {
            var lk = prefix + c.dataset[attr];
            try {
                if (localStorage.getItem(lk) === '1') {
                    if (!c.checked) { c.checked = true; keys.push(c.dataset[attr]); }
                    localStorage.removeItem(lk);
                }
            } catch (err) {}
        });
        if (keys.length) saveCheck(kind, keys, true);
    }
    adoptLocal('[data-spool-check]', 'spoolCheck', 'pcc-spool-ready-', 'spool');
    adoptLocal('[data-todo-check]', 'todoCheck', 'pcc-todo-', 'todo');

    // Abgehakte Spulen stehen in der AMS-Zuordnung oben (und werden bei eindeutiger Farbe vermutet) –
    // AMS-Anzeige und Zuordnungsdialog ohne Neuladen der Seite auffrischen
    var amsStale = false;
    function refreshAms() {
        if (!amsAssignEl) return;
        if (amsAssignEl.classList.contains('show')) { amsStale = true; return; }
        amsStale = false;
        return fetch(location.href, { credentials: 'same-origin' }).then(function (r) {
            if (!r.ok) throw new Error(r.status);
            return r.text();
        }).then(function (html) {
            var doc = new DOMParser().parseFromString(html, 'text/html');
            ['#amsAssignModal .modal-body', '#amsNowSlots', '#amsNowHint'].forEach(function (sel) {
                var cur = document.querySelector(sel), fresh = doc.querySelector(sel);
                if (cur && fresh) cur.innerHTML = fresh.innerHTML;
            });
        }).catch(function () { amsStale = true; });
    }
    if (amsAssignEl) amsAssignEl.addEventListener('hidden.bs.modal', function () { if (amsStale) refreshAms(); });

    // Handy-Ansicht: vorbereitete Spulen abhaken (neue erscheinen unabgehakt)
    document.querySelectorAll('[data-spool-check]').forEach(function (c) {
        function mark() {
            var li = c.closest('[data-spool-row]');
            if (li) li.classList.toggle('plan-spool-new', !c.checked);
            var open = document.querySelectorAll('[data-spool-check]:not(:checked)').length;
            var badge = document.getElementById('spoolOpenCount');
            if (badge) { badge.textContent = open ? open + ' offen' : 'alle vorbereitet'; badge.className = 'badge ' + (open ? 'text-bg-warning' : 'text-bg-success'); }
        }
        c.addEventListener('change', function () {
            saveCheck('spool', [c.dataset.spoolCheck], c.checked, c).then(mark).then(refreshAms);
            mark();
        });
        mark();
    });

    // Handy-Ansicht: abgehakte AMS-Wechsel
    document.querySelectorAll('[data-todo-check]').forEach(function (c) {
        c.addEventListener('change', function () {
            saveCheck('todo', [c.dataset.todoCheck], c.checked, c);
        });
    });

    // ── Automatische Aktualisierung (auch für ein dauerhaft offenes Tablet) ──
    // Der Fingerabdruck steckt in der Seite: Weicht er vom Server ab (Plan geändert, Druck gestartet/beendet,
    // neue AMS-Daten, oder die Seite kam nach einem Aussetzer aus dem Cache), lädt die Seite neu.
    // Fortschritt und Restzeit laufen ohne Neuladen mit. Weil die Zeiten im Plan an der Uhr hängen,
    // lädt die Seite außerdem alle paar Minuten komplett neu, sobald niemand sie bedient.
    var POLL_MS = 5000;             // Abfrageintervall
    var MIN_AGE_MS = 10000;         // frühestens so lange nach dem Laden erneut laden (Schutz vor Schleifen)
    var QUIET_MS = 5000;            // nach Antippen/Tippen so lange warten, bevor neu geladen wird
    var FULL_RELOAD_MS = 5 * 60000; // spätestens dann komplett neu laden …
    var IDLE_MS = 60000;            // … wenn so lange niemand die Seite bedient hat
    var ABANDON_MS = 5 * 60000;     // offener Dialog/fokussiertes Feld gilt danach als verlassen
    var OFFLINE_AFTER = 3;          // so viele Fehlschläge in Folge → Hinweis „Server nicht erreichbar“
    if (document.body.dataset.planAutorefresh) {
        var stamp = document.body.dataset.planStamp || null;
        var loadedAt = Date.now(), lastInput = 0, failures = 0, polling = false;
        ['pointerdown', 'keydown', 'wheel', 'touchstart'].forEach(function (ev) {
            document.addEventListener(ev, function () { lastInput = Date.now(); }, { passive: true, capture: true });
        });
        // Haken (Spulen, AMS-Wechsel) speichern sofort und bleiben nach dem Tippen fokussiert – sie dürfen das
        // Neuladen nicht aufhalten (sonst steht die Seite nach dem Abhaken minutenlang, auch bei Druckende).
        // Aufhalten darf nur, was beim Neuladen verloren ginge: offener Dialog, Text-/Zahlenfeld, Auswahlliste,
        // angehakte Auswahl im Planer (Plates/Einträge zum Hinzufügen/Entfernen).
        var NO_TEXT = /^(checkbox|radio|button|submit|reset|range|color|file|image|hidden)$/;
        var unsaved = function () {
            var a = document.activeElement;
            if (document.querySelector('.modal.show')) return true;
            if (a && (a.tagName === 'TEXTAREA' || a.tagName === 'SELECT' || a.isContentEditable)) return true;
            if (a && a.tagName === 'INPUT' && !NO_TEXT.test((a.type || 'text').toLowerCase())) return true;
            return !!document.querySelector('input[type="checkbox"][data-plate-id]:checked, input[type="checkbox"][data-entry-id]:checked');
        };
        var mayReload = function (now) {
            var idle = now - lastInput;
            return now - loadedAt >= MIN_AGE_MS && idle >= QUIET_MS && (!unsaved() || idle >= ABANDON_MS);
        };
        var setOffline = function (off) {
            document.querySelectorAll('[data-plan-offline]').forEach(function (el) { el.classList.toggle('d-none', !off); });
        };
        var applyLive = function (live) {
            if (!live) return;
            document.querySelectorAll('[data-live]').forEach(function (el) {
                var v = live[el.dataset.live];
                if (v !== null && v !== undefined && v !== '') el.textContent = v;
            });
            if (live.percent !== null && live.percent !== undefined) {
                document.querySelectorAll('[data-live-bar]').forEach(function (el) { el.style.width = live.percent + '%'; });
            }
        };
        var check = function () {
            if (polling || document.hidden) return;
            polling = true;
            // Hängende Anfrage (WLAN weg) abbrechen, sonst blockiert sie alle weiteren Prüfungen
            var ctrl = window.AbortController ? new AbortController() : null;
            var abort = ctrl ? setTimeout(function () { ctrl.abort(); }, 15000) : null;
            fetch('/api/plan/status', { cache: 'no-store', headers: { 'Accept': 'application/json' },
                                        signal: ctrl ? ctrl.signal : undefined }).then(function (r) {
                // Sitzung abgelaufen → Weiterleitung zum Login; neu laden zeigt die Anmeldung
                if (r.redirected || r.status === 401) { reload(); return null; }
                if (!r.ok) throw new Error('HTTP ' + r.status);
                return r.json();
            }).then(function (s) {
                if (!s) return;
                failures = 0;
                setOffline(false);
                applyLive(s.live);
                if (stamp === null) stamp = s.stamp;
                var now = Date.now();
                if (!mayReload(now)) return;
                if (s.stamp !== stamp || (now - loadedAt >= FULL_RELOAD_MS && now - lastInput >= IDLE_MS)) reload();
            }).catch(function () {
                failures += 1;
                if (failures >= OFFLINE_AFTER) setOffline(true);
            }).then(function () { clearTimeout(abort); polling = false; });
        };
        setInterval(check, POLL_MS);
        // Tablet aufgeweckt, Tab wieder sichtbar oder Netz zurück → sofort prüfen statt aufs Intervall zu warten
        document.addEventListener('visibilitychange', function () { if (!document.hidden) check(); });
        window.addEventListener('online', check);
        window.addEventListener('focus', check);
        window.addEventListener('pageshow', function (e) { if (e.persisted) check(); });
        document.addEventListener('resume', check);     // Chrome hat die Seite eingefroren und wieder aufgeweckt
        check();
    }
})();
