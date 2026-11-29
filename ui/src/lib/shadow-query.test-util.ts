// Tests read a chat message through its shadow root (CHAT-01), as a person
// sees it: the app's own selectors no longer reach inside.

/** The text of *node*, including what its descendants' open shadow roots hold. */
export function deepText(node: Node | null | undefined): string {
	if (node == null) return "";
	if (node.nodeType === Node.TEXT_NODE) return node.textContent ?? "";
	let out = "";
	const shadow = node instanceof Element ? node.shadowRoot : null;
	if (shadow !== null) for (const child of shadow.childNodes) if (child.nodeName !== "STYLE") out += deepText(child);
	for (const child of node.childNodes) out += deepText(child);
	return out;
}

/** The first element under *root* matching *selector*, looking through open shadow roots. */
export function deepQuery<E extends Element = Element>(root: ParentNode, selector: string): E | null {
	const direct = root.querySelector<E>(selector);
	if (direct !== null) return direct;
	for (const el of root.querySelectorAll("*")) {
		if (el.shadowRoot !== null) {
			const found = deepQuery<E>(el.shadowRoot, selector);
			if (found !== null) return found;
		}
	}
	return null;
}
