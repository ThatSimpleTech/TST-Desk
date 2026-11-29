// Hydrate KaTeX placeholders that renderMarkdown() left as source (TD-4706).
// Same split as mermaid: marked stays sync and katex stays off the first
// paint so a transcript with no math does not pay for the fonts.

import katex from "katex";
// The document copy declares KaTeX's font faces, which reach into a shadow
// root; the rules themselves are added to the message's root (CHAT-01).
import "katex/dist/katex.min.css";
import katexCss from "katex/dist/katex.min.css?inline";
import { renderFence } from "./markdown";
import { addRootStyles } from "./message-root";

// @font-face rules name fonts by relative URL, which a stylesheet built from
// a string cannot resolve; the document copy above supplies them.
const ROOT_KATEX_CSS = katexCss.replace(/@font-face\s*\{[^}]*\}/g, "");

function fallback(node: Element, tex: string, display: boolean): void {
	node.outerHTML = display ? renderFence(tex, "latex") : `<code>${escapeHtml(tex)}</code>`;
}

function escapeHtml(text: string): string {
	return text
		.replace(/&/g, "&amp;")
		.replace(/</g, "&lt;")
		.replace(/>/g, "&gt;")
		.replace(/"/g, "&quot;");
}

/** Turn `.md-katex-ph` placeholders under *root* into KaTeX HTML. */
export function hydrateKatex(root: HTMLElement): void {
	const nodes = [...root.querySelectorAll(".md-katex-ph:not([data-hydrated])")];
	const shadow = root.getRootNode();
	if (nodes.length > 0 && shadow instanceof ShadowRoot) addRootStyles(shadow, ROOT_KATEX_CSS);
	for (const node of nodes) {
		const tex = node.querySelector(".md-katex-src")?.textContent ?? "";
		const display = node.getAttribute("data-display") === "1";
		try {
			const html = katex.renderToString(tex, {
				displayMode: display,
				throwOnError: true,
				output: "html",
				strict: "ignore",
			});
			const wrap = document.createElement("span");
			wrap.className = `md-katex md-katex-${display ? "display" : "inline"}`;
			wrap.innerHTML = html;
			wrap.setAttribute("data-hydrated", "");
			node.replaceWith(wrap);
		} catch {
			fallback(node, tex, display);
		}
	}
}
