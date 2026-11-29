// The folder trust card shows what is being trusted, not only its path
// (SECUX2-01, audit of 0.5.8): the first lines of each file, and the rest
// on request.

export const PREVIEW_LINES = 40;

export interface Preview {
	shown: string;
	/** Lines left off the preview; 0 when it is the whole file. */
	hidden: number;
}

export function previewOf(text: string, expanded: boolean): Preview {
	const lines = text.replace(/\r?\n$/, "").split("\n");
	if (expanded || lines.length <= PREVIEW_LINES) return { shown: lines.join("\n"), hidden: 0 };
	// A cut CRLF line keeps its line end out of view (round 3 review).
	const cut = lines.slice(0, PREVIEW_LINES).join("\n").replace(/\r$/, "");
	return { shown: cut, hidden: lines.length - PREVIEW_LINES };
}

export interface TextPart {
	text: string;
	local: boolean;
	/** A character that shows as nothing, or reorders what is shown: drawn
	 *  as its code point instead (review of TD-5414). */
	invisible?: boolean;
}

// Format characters (zero-width, bidi controls, Unicode tags), every
// default-ignorable code point (variation selectors, the grapheme joiner,
// Hangul fillers: round 2 review of TD-5414), private use, and controls
// other than tab and newline; a carriage return only when no newline
// follows it, so a CRLF file reads as it is. The model reads them all; a
// screen shows none of them.
const INVISIBLE =
	/[\p{Cf}\p{Co}\p{Default_Ignorable_Code_Point}\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F]|\r(?!\n)/u;
const INVISIBLE_ALL = new RegExp(INVISIBLE.source, "gu");

/** Whether *text* holds a character the card has to draw as its code point. */
export function hasInvisible(text: string): boolean {
	return INVISIBLE.test(text);
}

function reveal(part: TextPart): TextPart[] {
	const out: TextPart[] = [];
	let at = 0;
	for (const m of part.text.matchAll(INVISIBLE_ALL)) {
		const i = m.index ?? 0;
		if (i > at) out.push({ ...part, text: part.text.slice(at, i) });
		const code = m[0].codePointAt(0) ?? 0;
		out.push({ text: `⟨U+${code.toString(16).toUpperCase().padStart(4, "0")}⟩`, local: part.local, invisible: true });
		at = i + m[0].length;
	}
	if (at < part.text.length) out.push({ ...part, text: part.text.slice(at) });
	return out;
}

/** *shown* split at *marks* (TD-5401): a marked part is a value the log hides. */
export function markedParts(shown: string, marks: number[][] | undefined): TextPart[] {
	const parts: TextPart[] = [];
	let at = 0;
	for (const [start, until] of [...(marks ?? [])].sort((a, b) => a[0] - b[0])) {
		if (start < at || start >= shown.length) continue;
		// A mark that ran to the end of the file still marks what is shown:
		// the preview drops only the final line end (round 3 review).
		const end = Math.min(until, shown.length);
		if (start > at) parts.push({ text: shown.slice(at, start), local: false });
		parts.push({ text: shown.slice(start, end), local: true });
		at = end;
	}
	if (at < shown.length) parts.push({ text: shown.slice(at), local: false });
	return parts.flatMap(reveal);
}
