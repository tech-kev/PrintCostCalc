// FTP-Sync anfordern und auf das Ergebnis des Hintergrund-Workers warten.
// pccSync() liefert ein Promise mit {state, message}:
//   state 'ok'        – Sync durchgelaufen (message z. B. „3 neue Dateien, 12 gesamt“)
//   state 'error'     – Sync fehlgeschlagen (message mit Grund und nächstem Versuch)
//   state 'pending'   – nach MAX_WAIT_MS noch kein Ergebnis, läuft weiter im Hintergrund
//   state 'no-worker' – kein Hintergrund-Worker aktiv, der Sync wird nicht ausgeführt
// Wird abgelehnt (reject), wenn die Anforderung selbst scheitert (z. B. FTP nicht konfiguriert).
(function () {
    var POLL_MS = 2000;
    var MAX_WAIT_MS = 180000;  // Verbindungsaufbau bis 30 s, dazu Downloads neuer Dateien

    function getJson(url, opts) {
        return fetch(url, opts).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (d) {
                if (!r.ok) throw new Error(d.error || d.message || ('HTTP ' + r.status));
                return d;
            });
        });
    }

    window.pccSync = function () {
        return getJson('/api/ftp/sync', { method: 'POST' }).then(function (req) {
            var url = '/api/ftp/sync/status?since=' + encodeURIComponent(req.requested_at || '');
            var start = Date.now();
            return new Promise(function (resolve) {
                function again() {
                    if (Date.now() - start > MAX_WAIT_MS) {
                        resolve({ state: 'pending', message: 'Sync läuft noch im Hintergrund – das Ergebnis steht danach in den Einstellungen.' });
                    } else {
                        setTimeout(poll, POLL_MS);
                    }
                }
                function poll() {
                    getJson(url).then(function (st) {
                        if (st.done) {
                            // Der Hinweis „schlägt fehl“ der Seite ist jetzt veraltet – das frische Ergebnis ersetzt ihn
                            document.querySelectorAll('[data-sync-status]').forEach(function (el) { el.remove(); });
                            // message: „Fehler: <Grund> (nächster Versuch in N min)“
                            resolve(st.ok ? { state: 'ok', message: st.message }
                                          : { state: 'error', message: st.message.replace(/^Fehler: /, 'Sync fehlgeschlagen: ') });
                        } else if (!st.worker_alive) {
                            resolve({ state: 'no-worker', message: 'Kein Hintergrund-Worker aktiv – der Sync wird nicht ausgeführt. Status in den Einstellungen prüfen.' });
                        } else {
                            again();
                        }
                    }).catch(again);
                }
                setTimeout(poll, 1000);
            });
        });
    };
})();
