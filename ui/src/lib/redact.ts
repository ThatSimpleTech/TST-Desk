// Secret redaction for any text the UI hands to a human (TD-1008 graft).
//
// Mirrors core's redact_secrets (tstd/logging.py SECRET_PATTERNS) — the
// daemon already redacts at event-log insertion (TD-1405), this is the belt:
// anything pasted out of the app (diagnostics report) gets one more pass so
// a future daemon path that forgets to redact can't leak through the UI.
// Wider than core's on purpose: Bearer headers and dashed key forms are
// cheap to catch here, and over-redaction in a diagnostics report is
// harmless. Pure module, no runes. It also cleans OS notification banners
// (os-notify.ts), which a person reads, so the sk- rule is core's (TD-5161).

/** What stands where a secret was, here and in the daemon's own texts (tstd/logging.py). */
export const REDACTED = "[REDACTED]";

// A run after "sk-" that reads as words, not a key (core's _SK_WORDS,
// TD-5160): short lowercase or Title-case words with up to four digits,
// short acronyms or short numbers, split by "-" or "_".
const SK_WORD = "(?:[A-Z]?[a-z]{1,24}[0-9]{0,4}|[A-Z]{1,4}[0-9]{0,4}|[0-9]{1,8})";
const SK_WORDS = `${SK_WORD}(?:[-_]+${SK_WORD})*[-_]*(?![a-zA-Z0-9_-])`;
const SK_WORD_FULL = new RegExp(`^${SK_WORD}$`);
const SK_RUN_CHAR = /[a-zA-Z0-9_-]/;
const SK_KEY_START = /[a-zA-Z0-9]/;

/**
 * sk-… API keys, including dashed forms (sk-ant-…). Straight after a
 * lowercase letter a run that reads as words is let go, so a path such as
 * "tst-desk-gap-audit-2026-10-14.md" keeps its name. Exactly what this regex
 * finds, in one pass (TD-5449): the regex's lookahead read to the end of the
 * run at every "sk-", so a run of "xsk-" was quadratic.
 */
export const SK_KEY_SOURCE = `(?:(?<![a-z])|(?!sk-${SK_WORDS}))sk-[a-zA-Z0-9][a-zA-Z0-9_-]{15,}`;

/**
 * Where the last segment of text[start, end) that isn't a word starts; -1 if
 * none. Every segment after it is a word, so the text from a segment start
 * reads as words exactly when it starts after this one. One number per run,
 * so memory doesn't grow with the run (TD-5449 review).
 */
function lastNonWord(text: string, start: number, end: number): number {
	let last = -1;
	let at = start;
	for (let i = start; i <= end; i++) {
		if (i === end || text[i] === "-" || text[i] === "_") {
			if (i > at && !SK_WORD_FULL.test(text.slice(at, i))) last = at;
			at = i + 1;
		}
	}
	return last;
}

/** Where the sk- keys in *text* are, as [start, end) pairs, in order. */
export function skKeySpans(text: string): [number, number][] {
	const spans: [number, number][] = [];
	let pos = 0;
	let runFrom = -1;
	let runEnd = -1;
	let lastBad: number | null = null; // of the current run, read when first needed
	for (let at = text.indexOf("sk-", pos); at >= 0; at = text.indexOf("sk-", pos)) {
		const body = at + 3;
		if (body >= text.length || !SK_KEY_START.test(text[body])) {
			pos = at + 1;
			continue;
		}
		if (!(runFrom <= body && body < runEnd)) {
			// A new run: every later body in it ends at the same place.
			runFrom = body;
			runEnd = body;
			while (runEnd < text.length && SK_RUN_CHAR.test(text[runEnd])) runEnd++;
			lastBad = null;
		}
		if (runEnd - body < 16) {
			pos = at + 1;
			continue;
		}
		const prev = at > 0 ? text[at - 1] : "";
		if (prev >= "a" && prev <= "z") {
			lastBad ??= lastNonWord(text, runFrom, runEnd);
			if (body > lastBad) {
				pos = at + 1;
				continue;
			}
		}
		spans.push([at, runEnd]);
		pos = runEnd;
	}
	return spans;
}

function redactSkKeys(text: string): string {
	const spans = skKeySpans(text);
	if (spans.length === 0) return text;
	let out = "";
	let last = 0;
	for (const [start, end] of spans) {
		out += text.slice(last, start) + REDACTED;
		last = end;
	}
	return out + text.slice(last);
}

const SECRET_PATTERNS: RegExp[] = [
	/github_pat_[a-zA-Z0-9_]{20,}/g,
	/ghp_[a-zA-Z0-9]{20,}/g,
	/ghu_[a-zA-Z0-9_]{20,}/g,
	/ghr_[a-zA-Z0-9_]{20,}/g,
	/gho_[a-zA-Z0-9_]{20,}/g,
	/ghs_[a-zA-Z0-9_]{20,}/g,
	/AKIA[0-9A-Z]{16}/g,
	// Consumes the marker dashes too — assertion-shape note for tests.
	/-----BEGIN\s+(RSA |EC |DSA |OPENSSH )?PRIVATE KEY/g,
	/Bearer\s+\S+/g,
];

/** Replace known credential patterns with ``[REDACTED]``. */
export function redact(text: string): string {
	let out = redactSkKeys(text);
	for (const pattern of SECRET_PATTERNS) out = out.replace(pattern, REDACTED);
	return out;
}
