// A password that only its name gives away, taken out of a notice (TD-5612). The engine does
// the same for an alert, a mail, a message and the card: core/tstd/named_secrets.py, which says
// why this is no part of redact(). Both are tested with core/tests/fixtures/named_secrets.json.

import { REDACTED } from "./redact";

const PAIR = new RegExp(
	[
		// "password": and \"password\": and 'password':
		String.raw`(?<!\\)(?<slash>\\*)(?<quote>["'])(?<field>[A-Za-z0-9_ .-]{1,80})\k<slash>\k<quote>\s*:\s*`,
		// API_KEY=, --api-key=, user[password]= and api_key = "...
		String.raw`(?<![A-Za-z0-9_.-])(?<set>[A-Za-z0-9_.-]+)\]?(?:=(?!=)|[ \t]=[ \t](?=["']))`,
		// --password and -Password, with the value behind it
		String.raw`(?<![A-Za-z0-9_-])--?(?<flag>[A-Za-z][A-Za-z0-9_-]*)(?:\s|\\\n)+`,
	].join("|"),
	"g",
);
const NAME_WORDS = /[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+/g;
/** Also at the end of a word: PGPASSWORD, authtoken. */
const SECRET = /(?:password|passwd|secret|token|apikey)$|^key$/;
/** Such a flag has no value: what stands behind it is something else. */
const NO_VALUE = /^no-|-stdin$/;
/** It says where the secret is, or that there is none. */
const NO_SECRET =
	/^(?:"?\$(?:env:)?(?:[A-Z_][A-Z0-9_]*|\{[A-Z_][A-Z0-9_]*\})"?|"?\$(?:\(.*)?|%[A-Z_][A-Z0-9_]*%|true|false|null|None)$/s;
const SCALAR = /(?![{[](?!REDACTED))[^\s,}"']*/y;

/** The words of a name such as `API_KEY`, `--api-key` or `apiKey`, in small letters. */
export function nameWords(name: string): string[] {
	return (name.match(NAME_WORDS) ?? []).map((word) => word.toLowerCase());
}

/** Whether what has this name is a password, a secret, a token or a key. */
export function namesSecret(name: string): boolean {
	return nameWords(name).some((word) => SECRET.test(word));
}

/** *text* with [REDACTED] for each value whose name says that it is a secret. */
export function withoutNamedSecrets(text: string): string {
	let out = "";
	const openAt = quotesOf(text);
	let done = 0;
	let at = 0;
	for (;;) {
		PAIR.lastIndex = at;
		const found = PAIR.exec(text);
		if (found === null) return out + text.slice(done);
		at = PAIR.lastIndex;
		const { slash = "", field, set, flag } = found.groups ?? {};
		const name = field ?? set ?? flag ?? "";
		if (!namesSecret(name)) continue;
		if (flag !== undefined && (text[at] === "-" || NO_VALUE.test(name))) continue;
		const end = field === undefined ? wordEnd(text, at, openAt(found.index)) : fieldEnd(text, at, slash.length);
		if (end === at || NO_SECRET.test(text.slice(at, end))) continue;
		out += text.slice(done, at) + REDACTED;
		done = at = end;
	}
}

const LETTER = /\p{L}/u;

/** Which quotation mark is open at a place of *text*, asked from left to right. */
function quotesOf(text: string): (end: number) => string {
	let at = 0;
	let open = "";
	return (end) => {
		for (; at < end; at++) {
			const char = text[at] ?? "";
			if (char === "\\" && open !== "'") at++;
			else if (char === "\n") open = ""; // an apostrophe further up opens nothing here
			else if (open !== "") open = char === open ? "" : open;
			// "can't" has an apostrophe.
			else if (char === "'" && LETTER.test(text[at - 1] ?? "") && LETTER.test(text[at + 1] ?? "")) continue;
			else if (char === '"' || char === "'") open = char;
		}
		return open;
	};
}

/** Where the value of a JSON field ends whose quotation marks have *slashes* before them. */
function fieldEnd(text: string, at: number, slashes: number): number {
	const mark = text[at + slashes] ?? "";
	if ((mark !== '"' && mark !== "'") || /[^\\]/.test(text.slice(at, at + slashes))) {
		SCALAR.lastIndex = at;
		return at + (SCALAR.exec(text)?.[0].length ?? 0);
	}
	for (let place = text.indexOf(mark, at + slashes + 1); place >= 0; place = text.indexOf(mark, place + 1)) {
		let before = place;
		while (text[before - 1] === "\\") before--;
		const more = place - before - slashes;
		if (more >= 0 && more % (2 * (slashes + 1)) === 0) return place + 1;
	}
	return text.length; // it was cut
}

/** Where the word of a command ends that begins at *at*, inside the quotation mark *outer*. */
function wordEnd(text: string, begin: number, outer: string): number {
	let at = begin;
	if (outer !== "" && text[at] === outer && /[\p{L}\p{N}]/u.test(text[at + 1] ?? "")) outer = "";
	let kept = at + 1; // one letter, or as far as the last quotation mark
	while (at < text.length) {
		const char = text[at] ?? "";
		if (/[\s;&|<>()`]/.test(char) || char === outer) break;
		if (char === "\\") {
			if (outer !== "" && text[at + 1] === outer) {
				// \"correct horse\" inside "..."
				const end = text.indexOf(`\\${outer}`, at + 2);
				at = kept = end < 0 ? text.length : end + 2;
			} else at += 2;
		} else if (char === '"' || char === "'") at = kept = quoteEnd(text, at);
		else at++;
	}
	at = Math.min(at, text.length);
	// The end of a sentence is none of it.
	while (at > kept && /[.,?]/.test(text[at - 1] ?? "") && /^[ \n\t]?$/.test(text[at] ?? "")) at--;
	return at;
}

/** Behind the quotation mark that closes the one at *at*, or the end of a text that was cut. */
function quoteEnd(text: string, at: number): number {
	const mark = text[at++];
	while (at < text.length && text[at] !== mark) at += text[at] === "\\" && mark === '"' ? 2 : 1;
	return Math.min(at + 1, text.length);
}
