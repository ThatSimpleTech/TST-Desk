// A tool call in plain words, for a notice (TD-5612). The engine says the same on the card at
// the end and in an alert: core/tstd/call_words.py, which says why. Both are tested with
// core/tests/fixtures/call_words.json, and the arguments below the words with alert_buttons.json.

import { namesSecret, nameWords, withoutNamedSecrets } from "./named-secrets";
import { redact, REDACTED } from "./redact";
import { hasHidden } from "./reveal";

/** What a system's banner shows without being opened: about two lines, or so many short ones. */
export const WHOLE_CHARS = 100;
const MOST_LINES = 4;

const LOOK = "Look at a page in the browser";
/** For a tool of the app's that has no words of its own here. */
const BROWSER = "Use the browser";
const COMPUTER = "Use your computer";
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

/** With who asks in front, when that is a helper. */
const CALL =
	/^((?:Check|Worker)(?: \d+| "[^"\n]*")?(?: \(research\))?: )?Call ([\w.-]+)\((.*)\)( in its worktree)?$/s;

/** The summary, or what its tool does when it would show the arguments as JSON. */
export function callWords(summary: string): string {
	const call = CALL.exec(summary);
	if (call === null) return summary;
	const [, who = "", name = "", args = "", where = ""] = call;
	return who + toolWords(name, args) + where;
}

function toolWords(name: string, args: string): string {
	if (Object.hasOwn(WORDS, name)) return WORDS[name] ?? name;
	if (name === "browser_navigate") return `Open ${hostIn(args) || "a page"} in the browser`;
	const at = name.indexOf("__");
	if (at > 0 && name.length > at + 2) return `Use ${spaced(name.slice(at + 2))} of ${name.slice(0, at)}`;
	if (name.startsWith("github_")) return `Use ${spaced(name.slice(7))} of GitHub`; // the one that is built in
	if (name.startsWith("browser_")) return BROWSER;
	if (name.startsWith("desktop_")) return COMPUTER;
	return `Use ${spaced(name)}`;
}

/** A word in the name of an argument that says nothing to a person: a part of a page or a place
 *  on it, and what only a program knows. */
const NO_MEANING = new Set("coordinate coordinates dx dy id ids ref selector uuid x y".split(" "));
/** What it types may be a password. */
const TYPES = /^(?:(?:browser|desktop)_type|(?:.*__)?type_text)$/;

/** The words, and below them each argument as `name: value`: all that the call does. Null where
 *  a person could not read all of it in a notice: something is long, was taken out, is nested,
 *  or says nothing to them. */
export function withArguments(summary: string, args: Readonly<Record<string, unknown>>): string | null {
	const tool = CALL.exec(summary)?.[2];
	if (tool === undefined || TYPES.test(tool)) return null;
	if ([BROWSER, COMPUTER].includes(toolWords(tool, ""))) return null; // they don't say what it does
	const lines = [callWords(summary)];
	for (const [name, value] of Object.entries(args)) {
		const said = shown(name, value);
		if (said === null) return null;
		lines.push(`${tool === "browser_navigate" && name === "url" ? "address" : spaced(name)}: ${said}`);
	}
	const text = lines.join("\n");
	return lines.length <= MOST_LINES && text.length <= WHOLE_CHARS ? text : null;
}

/** *value* as a person reads it on one line, or null when they can't. */
function shown(name: string, value: unknown): string | null {
	if (namesSecret(name) || nameWords(name).some((word) => NO_MEANING.has(word))) return null;
	if (/[\r\n]/.test(`${name}${value}`) || hasHidden(`${name}${value}`)) return null;
	if (typeof value === "number" || typeof value === "boolean") return String(value);
	if (typeof value !== "string" || value !== value.trim() || value.includes(REDACTED)) return null;
	return withoutNamedSecrets(redact(value)) === value ? value || '""' : null;
}
