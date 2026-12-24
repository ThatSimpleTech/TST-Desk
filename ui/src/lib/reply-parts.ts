// How a reply's ordered parts become rows (TD-5522).
//
// A long turn calls the same tool many times in a row, and a row for each
// told the reader nothing: a run of finished calls to one tool folds into one
// row, "fs_read × 12", that opens to the calls. The parts themselves are
// untouched; this only groups what is drawn. `index` is a part's place in the
// reply, which its fold state is keyed by.

import type { ChatPart, ToolBlock } from "./chat-message";

export type ReplyRow =
	| { kind: "part"; index: number; part: ChatPart }
	| { kind: "run"; index: number; name: string; blocks: ToolBlock[] };

/** Calls that keep a row of their own: each has its own job, file or question
 *  to show, and a count would hide it. */
const OWN_ROW: ReadonlySet<string> = new Set([
	"send_file",
	"delegate",
	"workflow",
	"ask_user",
	"exit_plan_mode",
	"show_artifact",
]);

/** A call folds into a run once it is over: a running one shows its work. */
function folds(block: ToolBlock, rowComplete: boolean): boolean {
	return !OWN_ROW.has(block.name) && (rowComplete || block.status !== undefined);
}

export function replyRows(parts: readonly ChatPart[], rowComplete: boolean): ReplyRow[] {
	const rows: ReplyRow[] = [];
	parts.forEach((part, index) => {
		// Only the last part still streams: reading its text here would group
		// the whole reply again at every word.
		if (part.kind === "text" && index < parts.length - 1 && part.text === "") return;
		const last = rows[rows.length - 1];
		if (part.kind !== "tool" || !folds(part.tool, rowComplete)) {
			rows.push({ kind: "part", index, part });
			return;
		}
		if (last?.kind === "run" && last.name === part.tool.name) {
			last.blocks.push(part.tool);
			return;
		}
		rows.push({ kind: "run", index, name: part.tool.name, blocks: [part.tool] });
	});
	// One call is no run: it keeps the fold it always had.
	return rows.map((row) =>
		row.kind === "run" && row.blocks.length === 1
			? { kind: "part", index: row.index, part: { kind: "tool", tool: row.blocks[0] } }
			: row,
	);
}

/** "fs_read × 12", with how many failed. */
export function runLabel(name: string, blocks: readonly ToolBlock[]): string {
	const failed = blocks.filter((block) => block.status === "error").length;
	return `${name} × ${blocks.length}${failed > 0 ? `, ${failed} failed` : ""}`;
}
