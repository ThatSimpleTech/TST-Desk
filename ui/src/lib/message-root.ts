// CHAT-01: a chat message renders in its own shadow root. The allow-list
// sanitizer (markdown.ts) stays the first wall; this is the second. Inside a
// shadow root a message's markup is out of reach of the app's selectors and
// styles, and nothing it holds can match or restyle the app around it: a
// reply that mimics an approval card is not found by code that looks for the
// real one, and no class it borrows picks up an app style.

import bodyCss from "./components/chat/markdown-body.css?inline";
import hljsCss from "./hljs-theme.css?inline";
import katexCss from "katex/dist/katex.min.css?inline";

// KaTeX's @font-face rules name fonts by relative URL, which a stylesheet
// built from a string cannot resolve. The document-level import in
// markdown-katex.ts declares the same faces, and font faces reach into a
// shadow root from the document, so the copy here drops them.
const FONT_FACE = /@font-face\s*\{[^}]*\}/g;
const MESSAGE_CSS = [bodyCss, hljsCss, katexCss.replace(FONT_FACE, "")].join("\n");

let shared: CSSStyleSheet | null | undefined;

/** One stylesheet every message root adopts, or null where that is unsupported. */
function sharedSheet(): CSSStyleSheet | null {
	if (shared !== undefined) return shared;
	try {
		const sheet = new CSSStyleSheet();
		sheet.replaceSync(MESSAGE_CSS);
		shared = sheet;
	} catch {
		// No constructable stylesheets (an older WebKit, jsdom): each root
		// carries its own <style> instead.
		shared = null;
	}
	return shared;
}

/** Give *host* an open shadow root with the message styles; return the element to render into. */
export function attachMessageRoot(host: HTMLElement): HTMLDivElement {
	const root = host.shadowRoot ?? host.attachShadow({ mode: "open" });
	const sheet = sharedSheet();
	if (sheet !== null && "adoptedStyleSheets" in root) {
		root.adoptedStyleSheets = [sheet];
	} else {
		const style = document.createElement("style");
		style.textContent = MESSAGE_CSS;
		root.append(style);
	}
	const body = document.createElement("div");
	body.className = "markdown";
	root.append(body);
	return body;
}
