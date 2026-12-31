// The websites a person types into the closed-off space's list (TD-5592): one on each
// line, and an address pasted from a browser counts as its website. The engine says
// which of them is no website's name.

export function websiteNames(typed: string): string[] {
	const names = typed
		.split(/[\s,;]+/)
		.map((each) => each.replace(/^[a-z][a-z0-9+.-]*:\/\//i, "").replace(/[/?#].*$/, "").toLowerCase())
		.filter((each) => each !== "");
	return [...new Set(names)];
}
