// Stamps the look on <html> before the first paint (TD-5567), so the window
// never starts in one look and turns into another; in Modern and Retro the
// light or dark theme the person picked, too. Classic starts as it always
// did: the app stamps its theme once it runs. A file of its own because the
// page's content security policy runs no inline script it has not hashed.
// The same keys and the same rules as src/lib/looks/looks.ts and readStoredTheme
// in src/lib/settings.svelte.ts; looks.test.ts runs this file against those.
(function () {
	var root = document.documentElement;
	var look = 'modern';
	var theme = null;
	try {
		var stored = localStorage.getItem('tst-desk:look');
		if (stored === 'classic' || stored === 'retro') look = stored;
		theme = localStorage.getItem('tst-desk:theme');
	} catch (e) {
		// Storage switched off reads as nothing stored.
	}
	root.setAttribute('data-look', look);
	// "system" is no stamp: the stylesheets ask the system themselves.
	if (look !== 'classic' && (theme === 'light' || theme === 'dark')) root.setAttribute('data-theme', theme);
})();
