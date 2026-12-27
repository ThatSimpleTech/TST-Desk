// CHAT-01: a chat message renders in its own shadow root. The allow-list
// sanitizer (markdown.ts) stays the first wall; this is the second. Inside a
// shadow root a message's markup is out of reach of the app's selectors and
// styles, and nothing it holds can match or restyle the app around it: a
// reply that mimics an approval card is not found by code that looks for the
// real one, and no class it borrows picks up an app style.

import bodyCss from "./components/chat/markdown-body.css?inline";
import hljsCss from "./hljs-theme.css?inline";
import looksCss from "./looks/message.css?inline";

const MESSAGE_CSS = [bodyCss, hljsCss, looksCss].join("\n");

const sheets = new Map<string, CSSStyleSheet | null>();

/** One stylesheet per CSS text, shared by every root; null where unsupported. */
function sharedSheet(css: string): CSSStyleSheet | null {
	if (sheets.has(css)) return sheets.get(css) ?? null;
	let sheet: CSSStyleSheet | null = null;
	try {
		sheet = new CSSStyleSheet();
		sheet.replaceSync(css);
	} catch {
		// No constructable stylesheets (an older WebKit, jsdom): each root
		// carries its own <style> instead.
		sheet = null;
	}
	sheets.set(css, sheet);
	return sheet;
}

/** Add *css* to the shadow root *root* once, adopted where it can be. */
export function addRootStyles(root: ShadowRoot, css: string): void {
	const sheet = sharedSheet(css);
	if (sheet !== null && "adoptedStyleSheets" in root) {
		if (!root.adoptedStyleSheets.includes(sheet)) {
			root.adoptedStyleSheets = [...root.adoptedStyleSheets, sheet];
		}
		return;
	}
	const mark = String(css.length) + ":" + css.slice(0, 40);
	if ([...root.querySelectorAll("style")].some((s) => s.dataset.css === mark)) return;
	const style = document.createElement("style");
	style.dataset.css = mark;
	style.textContent = css;
	root.prepend(style);
}

/** Give *host* an open shadow root with the message styles; return the element to render into. */
export function attachMessageRoot(host: HTMLElement): HTMLDivElement {
	const root = host.shadowRoot ?? host.attachShadow({ mode: "open" });
	addRootStyles(root, MESSAGE_CSS);
	const body = document.createElement("div");
	body.className = "markdown";
	root.append(body);
	return body;
}
