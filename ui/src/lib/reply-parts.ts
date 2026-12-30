// How a reply's ordered parts become rows (TD-5522, TD-5529).
//
// A long turn calls the same tool many times in a row, and a row for each
// told the reader nothing: a run of finished calls to one tool folds into one
// row, "fs_read × 12", that opens to the calls.
//
// The loop's own notes (a goal set, a review round) stood between the agent's
// sentences, about seven of them for a one-line fix. They gather in one line
// under the reply that opens to all of them. What the person must know stays
// where it happened: a pause, a changed goal, a step undone, a stronger model
// asked for advice (its answer stands with the notes).
//
// The reply is the result (TD-5607): what the agent answered about a step, an
// item or the goal stands in none of these rows, only in its thinking. Once the
// job has ended, all that came below its report folds into one row, "From the
// last check", with the notes: up to 20 rows stood there.
//
// The parts themselves are untouched; this only groups what is drawn. `index`
// is a part's place in the reply, which its fold state is keyed by.

import { CORRECTED } from "./chat-message";
import type { ChatPart, GoalNote, TodoNote, ToolBlock } from "./chat-message";

export type NotePart = Extract<ChatPart, { kind: "todo" } | { kind: "goal" }>;

export type ReplyRow =
	| { kind: "part"; index: number; part: ChatPart }
	| { kind: "run"; index: number; name: string; blocks: ToolBlock[] };

export interface ReplyLayout {
	rows: ReplyRow[];
	/** The loop's own notes, for the one line under the reply. */
	notes: NotePart[];
	/** What closes the reply, under that line: how the job ended. */
	closing: ChatPart[];
	/** Of a job that has ended: what the agent did after its report, for the same line. */
	after: ReplyRow[];
}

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

/** The loop's notes that stay on the reply. How the goal reads is none: the Plan pane has it (TD-5612). */
const LOUD_TODO: ReadonlySet<TodoNote["kind"]> = new Set([
	"paused",
	"advice_asked",
	"advice_failed",
]);

function quietTodo(note: TodoNote): boolean {
	return !LOUD_TODO.has(note.kind);
}

/** That a first version is ready stays in sight while it is being checked (TD-5601). */
function isQuiet(part: ChatPart, checking: boolean): part is NotePart {
	return part.kind === "todo" && quietTodo(part.todo) && !(checking && part.todo.result !== undefined);
}

/** An answer about a step or the goal says how far the work is: only that a step
 *  was undone, which changed the person's files, stays. */
function isForApp(part: ChatPart): boolean {
	return part.kind === "goal" && (part.goal.scope !== "step" || part.goal.undone.length === 0);
}

/** What a row under the report is that folds away: thinking, and calls that have nothing
 *  of their own to show. */
function foldsAfter(row: ReplyRow): boolean {
	if (row.kind === "run") return true;
	return row.part.kind === "reasoning" || (row.part.kind === "tool" && !OWN_ROW.has(row.part.tool.name));
}

const isText = (row: ReplyRow): boolean => row.kind === "part" && row.part.kind === "text" && row.part.text !== "";
const isCorrection = (row: ReplyRow): boolean =>
	row.kind === "part" && row.part.kind === "moved" && row.part.line === CORRECTED;

/** Take out of *rows* what the last check left below the report, and between a wrong report
 *  and the one that takes its place. */
function afterReport(rows: ReplyRow[]): ReplyRow[] {
	const last = rows.findLastIndex(isText);
	if (last < 0) return [];
	const anew = rows.findLastIndex(isCorrection);
	const report = rows.findLastIndex((row, at) => at < anew && isText(row));
	const after: ReplyRow[] = [];
	for (let at = rows.length - 1; at >= 0; at -= 1) {
		if (!(at > last || (report >= 0 && at > report && at < anew)) || !foldsAfter(rows[at])) continue;
		after.unshift(...rows.splice(at, 1));
	}
	return after;
}

/** "Yes.", "**Answer:** not closer, keep:": the most that stands before the
 *  reason in an answer line. */
const LEAD_CHARS = 32;
/** The daemon keeps this much of a reason (`goal_steps.py`): a note that long
 *  can be the start of a longer line (TD-5582). */
const REASON_CHARS = 500;
const ANSWER_ONLY = /^\W*(?:answer\W+)?(?:yes|no|closer|not closer|not sure|unsure)\W*$/i;

/** The text without its first line when that line is only the answer the note
 *  repeats, or null when the note does not say it all. */
function withoutAnswer(text: string, note: GoalNote): string | null {
	const lines = text.split("\n");
	const at = lines.findIndex((line) => line.trim() !== "");
	if (at < 0) return null;
	const line = lines[at].trim();
	const reason = (note.reason ?? "").trim();
	const cut = [...(note.reason ?? "")].length >= REASON_CHARS;
	const said = cut ? line.indexOf(reason) : line.length - reason.length;
	const repeated =
		reason === "" ? ANSWER_ONLY.test(line) : line.startsWith(reason, said) && said >= 0 && said <= LEAD_CHARS;
	return repeated ? lines.slice(at + 1).join("\n").trim() : null;
}

/** Each answer the notes repeat, by its text part's index: what is left of it. */
function repeatedAnswers(parts: readonly ChatPart[]): Map<number, string> {
	const left = new Map<number, string>();
	let saidLater = false;
	let note: GoalNote | null = null;
	for (let i = parts.length - 1; i >= 0; i -= 1) {
		const part = parts[i];
		if (part.kind === "goal") {
			// The comparison before the end is read off the agent's own reply, so
			// no line of that reply was only an answer.
			// One that sorts its replies has taken the answer out already (TD-5607).
			note = part.goal.scope === "goal" || part.clean ? null : part.goal;
		} else if (part.kind === "text") {
			// Only once the agent has said something after it: the last thing a
			// reply says is never taken away.
			const rest = note !== null && note.answer !== "unanswered" ? withoutAnswer(part.text, note) : null;
			if (rest !== null && (saidLater || rest !== "")) left.set(i, rest);
			saidLater ||= (rest ?? part.text) !== "";
			note = null;
		} else if (part.kind === "tool") {
			note = null;
		}
	}
	return left;
}

export function replyRows(parts: readonly ChatPart[], rowComplete: boolean, checking = !rowComplete): ReplyLayout {
	const rows: ReplyRow[] = [];
	const notes: NotePart[] = [];
	const closing: ChatPart[] = [];
	const answers = parts.some((part) => part.kind === "goal") ? repeatedAnswers(parts) : null;
	parts.forEach((part, index) => {
		if (isForApp(part)) return;
		if (isQuiet(part, checking)) {
			notes.push(part);
			return;
		}
		if (part.kind === "ending" || part.kind === "not_loaded") {
			closing.push(part);
			return;
		}
		const rest = answers?.get(index);
		if (rest !== undefined) {
			if (rest !== "") rows.push({ kind: "part", index, part: { kind: "text", text: rest } });
			return;
		}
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
	const after = rowComplete && closing.some((part) => part.kind === "ending") ? afterReport(rows) : [];
	// One call is no run: it keeps the fold it always had.
	const single = (row: ReplyRow): ReplyRow =>
		row.kind === "run" && row.blocks.length === 1
			? { kind: "part", index: row.index, part: { kind: "tool", tool: row.blocks[0] } }
			: row;
	return { rows: rows.map(single), notes, closing, after: after.map(single) };
}

/** "fs_read × 12", with how many failed. */
export function runLabel(name: string, blocks: readonly ToolBlock[]): string {
	const failed = blocks.filter((block) => block.status === "error").length;
	return `${name} × ${blocks.length}${failed > 0 ? `, ${failed} failed` : ""}`;
}
