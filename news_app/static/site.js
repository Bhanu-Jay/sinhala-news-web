// Shared by every page: masthead date and the light/dark theme button.
(function () {
    const today = document.getElementById('today');
    if (today) {
        try {
            today.textContent = new Date().toLocaleDateString('en-GB', {
                weekday: 'long', day: 'numeric', month: 'long', year: 'numeric',
            });
        } catch (e) { /* leave empty */ }
    }

    const btn = document.getElementById('theme-btn');
    if (btn) {
        btn.addEventListener('click', () => {
            const root = document.documentElement;
            const current = root.getAttribute('data-theme') ||
                (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
            const next = current === 'dark' ? 'light' : 'dark';
            root.setAttribute('data-theme', next);
            try { localStorage.setItem('ps-theme', next); } catch (e) { /* not persisted */ }
        });
    }
})();
