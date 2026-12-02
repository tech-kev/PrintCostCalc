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
                api('/api/ftp/sync', 'POST').then(function () {
                    message('Sync angefordert – läuft im Hintergrund. Die Seite aktualisiert sich gleich.', 'success');
                    setTimeout(reload, 8000);
                }).catch(fail);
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
                api('/api/plan/plates/' + d.plateId, 'PATCH', { status: d.value }).then(reload).catch(fail);
                break;
            case 'queue':
                queueAction(d.queueAction, el);
                break;
            case 'ams-edit':
                openAms();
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
            if (d.suggestions && d.suggestions.length) {
                html += '<h6>Vorschläge</h6><div class="d-flex flex-wrap gap-2 mb-3">';
                d.suggestions.forEach(function (s) {
                    html += '<button type="button" class="btn btn-sm btn-outline-primary" data-pick-spool="' + s.spool_id + '">' +
                        dot(s.colors || [], 14) + ' Ort ' + esc(s.location || '–') + ' · ' + esc(s.name || ('#' + s.spool_id)) +
                        ' · ΔE ' + s.delta_e + ' · ' + fmtG(s.remaining) + '</button>';
                });
                html += '</div>';
            }
            html += '<h6>Spule wählen</h6><input type="search" class="form-control form-control-sm mb-2" id="spoolFilter" placeholder="Ort, Name, Material…">' +
                '<div class="list-group" id="spoolList" style="max-height: 40vh; overflow-y: auto">';
            d.spools.forEach(function (s) {
                var txt = (s.location + ' ' + s.name + ' ' + s.material).toLowerCase();
                html += '<button type="button" class="list-group-item list-group-item-action plan-spool-option d-flex align-items-center gap-2 ' +
                    (s.id === d.spool_id ? 'active' : '') + (s.material_ok ? '' : ' text-body-secondary') +
                    '" data-pick-spool="' + s.id + '" data-text="' + esc(txt) + '">' + dot(s.colors, 16) +
                    '<span class="badge text-bg-secondary">' + esc(s.location || '–') + '</span>' +
                    '<span class="flex-grow-1 text-truncate">' + esc(s.name) + ' <small class="text-body-secondary">' + esc(s.material) + '</small></span>' +
                    '<small class="text-nowrap">' + fmtG(s.remaining) + '</small>' +
                    (s.delta_e !== null ? '<small class="text-nowrap text-body-secondary">ΔE ' + s.delta_e + '</small>' : '') +
                    '</button>';
            });
            html += '</div>';
            if (!d.spools.length) html += '<div class="text-body-secondary small">Keine Spulen aus Spoolman verfügbar.</div>';
            html += snapshotTable(d);
            body.innerHTML = html;
            var filter = document.getElementById('spoolFilter');
            filter.addEventListener('input', function () {
                var q = filter.value.toLowerCase();
                document.querySelectorAll('#spoolList [data-text]').forEach(function (b) {
                    b.style.display = b.dataset.text.indexOf(q) !== -1 ? '' : 'none';
                });
            });
        }).catch(function (err) {
            body.innerHTML = '<div class="alert alert-danger">' + esc(err.message) + '</div>';
        });
    }

    if (filModalEl) {
        filModalEl.addEventListener('click', function (e) {
            var b = e.target.closest('[data-pick-spool]');
            if (!b) return;
            chosenSpool = b.dataset.pickSpool;
            filModalEl.querySelectorAll('.plan-spool-option').forEach(function (o) {
                o.classList.toggle('active', o.dataset.pickSpool === chosenSpool);
            });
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

    function queueAction(action, el) {
        var body = { action: action };
        if (action === 'add') body.plate_ids = checkedIds('#availList');
        if (action === 'remove') body.plate_ids = checkedIds('#queueList');
        if (action === 'add_project') body.project_id = el.dataset.projectId;
        if (action === 'add_plate') { body.action = 'add'; body.plate_ids = [parseInt(el.dataset.plateId, 10)]; }
        if (action === 'remove_plate') { body.action = 'remove'; body.plate_ids = [parseInt(el.dataset.plateId, 10)]; }
        if ((body.action === 'add' || body.action === 'remove') && (!body.plate_ids || !body.plate_ids.length)) {
            message('Bitte zuerst Plates auswählen.', 'warning');
            return;
        }
        api('/api/plan/queue', 'POST', body).then(reload).catch(fail);
    }

    // Drag & Drop zwischen "Verfügbar" und "Im Plan"
    document.querySelectorAll('.plan-row[draggable]').forEach(function (row) {
        row.addEventListener('dragstart', function (e) {
            e.dataTransfer.setData('text/plain', 'plate:' + row.dataset.plateId + ':' + row.dataset.side);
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
            var action = zone.dataset.dropSide === 'plan' ? 'add' : 'remove';
            api('/api/plan/queue', 'POST', { action: action, plate_ids: [parseInt(parts[1], 10)] }).then(reload).catch(fail);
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

    // AMS manuell setzen
    var amsModalEl = document.getElementById('amsModal');
    var amsModal = amsModalEl ? new bootstrap.Modal(amsModalEl) : null;
    function openAms() { if (amsModal) amsModal.show(); }
    var amsForm = document.getElementById('amsForm');
    if (amsForm) {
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

    // Automatische Aktualisierung bei Planänderung, neuen AMS-Daten oder fertigem Druck
    var stamp = null;
    if (document.body.dataset.planAutorefresh) {
        setInterval(function () {
            if (document.querySelector('.modal.show') || document.hidden) return;
            fetch('/api/plan/status').then(function (r) { return r.json(); }).then(function (s) {
                if (stamp !== null && s.stamp !== stamp) reload();
                stamp = s.stamp;
            }).catch(function () {});
        }, 20000);
        fetch('/api/plan/status').then(function (r) { return r.json(); }).then(function (s) { stamp = s.stamp; }).catch(function () {});
    }
})();
