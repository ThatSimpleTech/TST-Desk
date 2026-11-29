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
	const lines = text.replace(/\n$/, "").split("\n");
	if (expanded || lines.length <= PREVIEW_LINES) return { shown: lines.join("\n"), hidden: 0 };
	return { shown: lines.slice(0, PREVIEW_LINES).join("\n"), hidden: lines.length - PREVIEW_LINES };
}

export interface TextPart {
	text: string;
	local: boolean;
}

/** *shown* split at *marks* (TD-5401): a marked part is a value the log hides. */
export function markedParts(shown: string, marks: number[][] | undefined): TextPart[] {
	const parts: TextPart[] = [];
	let at = 0;
	for (const [start, end] of [...(marks ?? [])].sort((a, b) => a[0] - b[0])) {
		if (start < at || end > shown.length) continue;
		if (start > at) parts.push({ text: shown.slice(at, start), local: false });
		parts.push({ text: shown.slice(start, end), local: true });
		at = end;
	}
	if (at < shown.length) parts.push({ text: shown.slice(at), local: false });
	return parts;
}
