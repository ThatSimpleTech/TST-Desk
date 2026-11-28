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
