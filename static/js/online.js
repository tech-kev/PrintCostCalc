/* PrintCostCalc — Banner „Server nicht erreichbar“
   navigator.onLine allein taugt nicht: Manche Tablets melden trotz WLAN dauerhaft „offline“ (z. B. nach dem
   Standby). Die Meldung des Browsers ist deshalb nur der Anlass, beim Server nachzufragen. */
(function () {
    var RETRY_MS = 2000;     // zweite Anfrage, bevor ein Ergebnis gilt: WLAN wacht oft erst auf, und beim
                             // Verbindungsabriss kommt die erste Anfrage manchmal noch durch
    var DOWN_MS = 5000;      // solange das Banner steht: so oft prüfen, ob der Server wieder da ist
    var WATCH_MS = 30000;    // Browser meldet offline, Server antwortet aber: weiter beobachten
    var TIMEOUT_MS = 8000;   // hängende Anfrage abbrechen
    var FAILS = 2;           // so viele Fehlschläge in Folge → Banner
    var banner = document.getElementById('offlineBanner');
    if (!banner) return;
    var timer = null, running = false, failures = 0, successes = 0;

    function ping() {
        var ctrl = window.AbortController ? new AbortController() : null;
        var abort = ctrl ? setTimeout(function () { ctrl.abort(); }, TIMEOUT_MS) : null;
        return fetch('/api/ping', { cache: 'no-store', signal: ctrl ? ctrl.signal : undefined })
            .then(function (r) { return r.ok; }, function () { return false; })
            .then(function (ok) { clearTimeout(abort); return ok; });
    }

    function schedule(ms) {
        clearTimeout(timer);
        timer = setTimeout(check, ms);
    }

    function check() {
        clearTimeout(timer);
        // Im Hintergrund nicht prüfen, visibilitychange stößt es wieder an
        if (running || document.hidden) return;
        // Browser meldet online und es steht kein Verdacht im Raum → nichts zu tun
        if (navigator.onLine && !failures) return;
        running = true;
        ping().then(function (ok) {
            running = false;
            failures = ok ? 0 : failures + 1;
            successes = ok ? successes + 1 : 0;
            if (ok) banner.classList.add('d-none');
            else if (failures >= FAILS) banner.classList.remove('d-none');
            if (!ok) schedule(failures >= FAILS ? DOWN_MS : RETRY_MS);
            else if (!navigator.onLine) schedule(successes >= 2 ? WATCH_MS : RETRY_MS);
        });
    }

    window.addEventListener('offline', function () { successes = 0; check(); });
    window.addEventListener('online', check);
    document.addEventListener('visibilitychange', check);
    check();
})();
