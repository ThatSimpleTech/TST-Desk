// The phone's own bars in the look's colours (TD-5567).
//
// In the Android app the strip above the page (clock, battery) and the one
// below it (navigation) belong to the app, and so does the empty screen
// before the page has drawn. The page says what lies next to them: the ground
// of its header, of its lowest line, and its own. All three are read from the
// drawn parts, so they are the look's tokens and need no list of their own.
//
// Classic answers "plain": the app keeps the dark bars it has always had.
//
// The app injects `TstDeskBars` into every frame, an artifact's too. So a
// change is only announced through it, and the app then asks the main frame.

/** Each as #rrggbb. */
export interface BarColours {
	/** Beside the header. */
	top: string;
	/** Beside the lowest line of the window. */
	foot: string;
	/** What an empty page shows. */
	page: string;
}

interface BarsScope {
	/** The Android app's side. No other host has it, nor has an older app. */
	TstDeskBars?: { changed?: () => void };
	__tstDeskBars?: () => BarColours | "plain" | null;
}

const SOLID = /^rgb\((\d+), (\d+), (\d+)\)$/;

/** The colour behind *el*: its own, or that of the nearest part around it
 *  that has a solid one. */
function groundOf(el: Element | null): string | null {
	for (let at = el; at !== null; at = at.parentElement) {
		const rgb = SOLID.exec(getComputedStyle(at).backgroundColor);
		if (rgb !== null) return `#${rgb.slice(1).map((n) => Number(n).toString(16).padStart(2, "0")).join("")}`;
	}
	return null;
}

/** Null while the window has not drawn its header yet. */
export function barColours(doc: Document = document): BarColours | "plain" | null {
	if (doc.documentElement.getAttribute("data-look") === "classic") return "plain";
	const part = (name: string): Element | null => doc.querySelector(`[data-part~="${name}"]`);
	const top = groundOf(part("header"));
	// Modern has a line at the foot; elsewhere the message box is the lowest,
	// and on a page without one it is the page itself.
	const foot = groundOf(part("foot") ?? part("composer") ?? doc.documentElement);
	const page = groundOf(doc.documentElement);
	return top === null || foot === null || page === null ? null : { top, foot, page };
}

/** Tell the Android app now and after every change of look or theme. Returns
 *  the stop function; does nothing without that app around the page. */
export function startPhoneBars(win: Window = window): () => void {
	const scope = win as Window & BarsScope;
	const app = scope.TstDeskBars;
	if (typeof app?.changed !== "function") return () => {};
	const answer = (): ReturnType<typeof barColours> => barColours(win.document);
	scope.__tstDeskBars = answer;
	// A frame later the parts a look adds or takes away are in place.
	const tell = (): void => void win.requestAnimationFrame(() => app.changed?.());
	const stamps = new MutationObserver(tell);
	stamps.observe(win.document.documentElement, { attributes: true, attributeFilter: ["data-look", "data-theme"] });
	const dark = win.matchMedia("(prefers-color-scheme: dark)");
	dark.addEventListener("change", tell);
	tell();
	return () => {
		stamps.disconnect();
		dark.removeEventListener("change", tell);
		if (scope.__tstDeskBars === answer) delete scope.__tstDeskBars;
	};
}
