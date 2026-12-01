/* PrintCostCalc — Darkmode (Hell / Dunkel / System), gespeichert pro Gerät */
(function () {
    var KEY = 'pcc-theme';
    var media = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
    var ICONS = { light: 'bi-sun', dark: 'bi-moon-stars', auto: 'bi-circle-half' };

    function getPref() {
        try { return localStorage.getItem(KEY) || 'auto'; } catch (e) { return 'auto'; }
    }

    function apply(pref) {
        var dark = pref === 'dark' || (pref === 'auto' && media && media.matches);
        document.documentElement.setAttribute('data-bs-theme', dark ? 'dark' : 'light');
        document.documentElement.setAttribute('data-theme-pref', pref);
        document.querySelectorAll('[data-theme-value]').forEach(function (btn) {
            var active = btn.getAttribute('data-theme-value') === pref;
            btn.classList.toggle('active', active);
            btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        });
        document.querySelectorAll('[data-theme-icon]').forEach(function (icon) {
            icon.className = 'bi ' + (ICONS[pref] || ICONS.auto);
            icon.setAttribute('data-theme-icon', '');
        });
    }

    document.addEventListener('click', function (e) {
        var btn = e.target.closest('[data-theme-value]');
        if (!btn) return;
        var pref = btn.getAttribute('data-theme-value');
        try { localStorage.setItem(KEY, pref); } catch (err) {}
        apply(pref);
    });

    if (media) {
        var onChange = function () { if (getPref() === 'auto') apply('auto'); };
        if (media.addEventListener) media.addEventListener('change', onChange);
        else if (media.addListener) media.addListener(onChange);
    }

    apply(getPref());
})();
