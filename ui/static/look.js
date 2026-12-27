// Stamps the look on <html> before the first paint (TD-5567), so the window
// never starts in one look and turns into another. A file of its own because
// the page's content security policy runs no inline script it has not hashed.
// The same key and the same rules as src/lib/looks/looks.ts; looks.test.ts
// runs this file against that one.
(function () {
	var look = 'modern';
	try {
		var stored = localStorage.getItem('tst-desk:look');
		if (stored === 'classic' || stored === 'retro') look = stored;
	} catch (e) {
		// Storage switched off reads as nothing stored.
	}
	document.documentElement.setAttribute('data-look', look);
})();
