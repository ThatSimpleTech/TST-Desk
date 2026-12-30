// A tool call in plain words, for a notice (TD-5612). The engine says the same on the card at
// the end and in an alert: core/tstd/call_words.py, which says why. Both are tested with
// core/tests/fixtures/call_words.json.

const LOOK = "Look at a page in the browser";
const WORDS: Readonly<Record<string, string>> = {
	browser_check: LOOK,
	browser_click: "Click in the browser",
	browser_pick: "Click in the browser",
	browser_read: LOOK,
	browser_screenshot: LOOK,
	browser_scroll: LOOK,
	browser_sign_in: "Sign in on a page in the browser",
	browser_type: "Type in the browser",
	browser_wait: LOOK,
	consult: "Ask another model",
	delegate: "Give work to a helper",
	desktop_click: "Click on your computer",
	desktop_launch: "Open a program on your computer",
	desktop_move: "Move the mouse on your computer",
	desktop_press_keys: "Press keys on your computer",
	desktop_screenshot: "Look at your screen",
	desktop_scroll: "Scroll on your computer",
	desktop_snapshot: "Look at your screen",
	desktop_type: "Type on your computer",
	desktop_windows: "Look at your screen",
	web_search: "Search the web",
	workflow: "Give work to helpers",
};

function spaced(name: string): string {
	return name.split(/[_\s]+/).filter((part) => part !== "").join(" ");
}

function hostIn(args: string): string {
	try {
		const url: unknown = (JSON.parse(args) as { url?: unknown } | null)?.url;
		return typeof url === "string" ? new URL(url).hostname : "";
	} catch {
		return "";
	}
}

/** The summary, or what its tool does when it would show the arguments as JSON. */
export function callWords(summary: string): string {
	const call = /^Call ([\w.-]+)\((.*)\)$/s.exec(summary);
	if (call === null) return summary;
	const name = call[1] ?? "";
	if (Object.hasOwn(WORDS, name)) return WORDS[name] ?? summary;
	if (name === "browser_navigate") return `Open ${hostIn(call[2] ?? "") || "a page"} in the browser`;
	const at = name.indexOf("__");
	if (at > 0 && name.length > at + 2) return `Use ${spaced(name.slice(at + 2))} of ${name.slice(0, at)}`;
	if (name.startsWith("github_")) return `Use ${spaced(name.slice(7))} of GitHub`; // the one that is built in
	if (name.startsWith("browser_")) return "Use the browser";
	if (name.startsWith("desktop_")) return "Use your computer";
	return `Use ${spaced(name)}`;
}
