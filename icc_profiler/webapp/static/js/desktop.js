// Desktop app only (python -m icc_profiler.desktop): tells the app which
// windows are open, so it can stop by itself when the last one closes.
(function () {
    const id = (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2)).replace(/-/g, '');
    const beat = () => fetch('/__desktop/beat/' + id, { method: 'POST', keepalive: true }).catch(() => {});
    beat();
    setInterval(beat, 15000);
    // pageshow with persisted = restored from the back/forward cache.
    addEventListener('pageshow', (e) => { if (e.persisted) beat(); });
    addEventListener('pagehide', () => navigator.sendBeacon('/__desktop/bye/' + id));
})();
