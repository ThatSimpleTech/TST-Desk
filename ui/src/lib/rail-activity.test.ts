// Tests for rail turn-activity (TD-1720).
//
// "running" is loop liveness, not a turn. The rail paints working / waiting
// / finished from busy + parked states, and the bound pane's turn evidence
// overlays the attached row.

import { describe, expect, it } from "vitest";
import {
	ACTIVITY_LABELS,
	ROW_TITLE_MAX_LEN,
	activityTone,
	rowActivity,
	rowTitle,
	rowTitleFull,
	rowWord,
	type ActivityRow,
} from "./rail-activity";

function row(over: Partial<ActivityRow> = {}): ActivityRow {
	return {
		sessionId: "abc12345-0000-0000-0000-000000000000",
		state: "running",
		busy: false,
		title: null,
		...over,
	};
}

describe("rowActivity", () => {
	it("does not treat running as working", () => {
		expect(rowActivity(row({ state: "running", busy: false }))).toBe("finished");
		expect(ACTIVITY_LABELS.finished).toBe("Done");
		expect(activityTone("finished")).toBe("muted");
	});

	it("busy on a live session is working", () => {
		expect(rowActivity(row({ state: "running", busy: true }))).toBe("working");
		expect(activityTone("working")).toBe("info");
	});

	it("awaiting approval is waiting even when busy is unset", () => {
		expect(rowActivity(row({ state: "awaiting_approval", busy: false }))).toBe("waiting");
		expect(activityTone("waiting")).toBe("warning");
	});

	it("paused and failed keep their own tones", () => {
		expect(rowActivity(row({ state: "paused" }))).toBe("paused");
		expect(activityTone("paused")).toBe("warning");
		expect(rowActivity(row({ state: "failed" }))).toBe("failed");
		expect(activityTone("failed")).toBe("danger");
	});

	it("a terminal session is finished even if busy was left on", () => {
		expect(rowActivity(row({ state: "complete", busy: true }))).toBe("finished");
		expect(rowActivity(row({ state: "cancelled", busy: true }))).toBe("finished");
	});

	it("the bound pane's turn evidence overlays the attached row", () => {
		const attached = row({ state: "running", busy: false });
		const bound = { sessionId: attached.sessionId, turnState: "running" as const, awaitingFirstToken: false };
		expect(rowActivity(attached, bound)).toBe("working");
		expect(
			rowActivity(attached, { ...bound, turnState: "awaiting_approval" }),
		).toBe("waiting");
		expect(rowActivity(attached, { ...bound, turnState: null })).toBe("finished");
		expect(
			rowActivity(attached, { sessionId: attached.sessionId, turnState: null, awaitingFirstToken: true }),
		).toBe("working");
	});

	it("an open chat a restart cut off says so, as the chat itself does", () => {
		const cut = row({ state: "interrupted", busy: false });
		const bound = { sessionId: cut.sessionId, turnState: "interrupted", awaitingFirstToken: false } as const;
		expect(rowActivity(cut, bound)).toBe("cut_off");
	});

	it("the review after a turn is work, as the title bar says", () => {
		const open = row();
		const bound = { sessionId: open.sessionId, turnState: null, awaitingFirstToken: false, reviewing: true };
		expect(rowActivity(open, bound)).toBe("working");
	});

	it("an opened chat has no mark, and its word still says how it ended", () => {
		const bound = { sessionId: row().sessionId, turnState: null, awaitingFirstToken: false };
		for (const [ended, word] of [
			["failed", "Failed"],
			["cut_off", "Cut off"],
			["needs_you", "Needs you"],
			["stopped", "Stopped"],
			[null, "Done"],
		] as const) {
			const seen = row({ attention: null, ended });
			for (const pane of [undefined, bound]) {
				expect(rowActivity(seen, pane)).toBe("finished"); // a quiet dot, no mark
				expect(rowWord(seen, pane)).toBe(word);
			}
		}
		expect(rowWord(row({ busy: true, ended: "failed" }))).toBe("Working");
	});

	it.each([
		["needs_you", "needs_you", "Needs you", "warning"],
		["not_finished", "not_finished", "Not finished", "danger"],
		["waiting", "waits", "Waiting", "muted"],
	] as const)("a chat that ended %s has the mark and the title of its card (TD-5607)", (card, activity, word, tone) => {
		const told = row({ attention: "needs_you", ended: "needs_you", card });
		expect(rowActivity(told)).toBe(activity);
		expect([rowWord(told), activityTone(rowActivity(told))]).toEqual([word, tone]);
		// Opened: no mark, and the word stays true.
		const seen = row({ attention: null, ended: "needs_you", card });
		expect([rowActivity(seen), rowWord(seen)]).toEqual(["finished", word]);
	});

	it("a chat that a command will wake waits, with no mark (TD-5602)", () => {
		const wakes = row({ busy: true, attention: null, ended: null, card: "waiting" });
		const open = { sessionId: wakes.sessionId, turnState: null, awaitingFirstToken: false, goesOn: true };
		for (const pane of [undefined, open]) {
			expect([rowActivity(wakes, pane), rowWord(wakes, pane)]).toEqual(["waits", "Waiting"]);
		}
		// The next turn takes the card away.
		expect(rowActivity(row({ busy: true, card: null }))).toBe("working");
		expect(rowActivity(wakes, { ...open, turnState: "running" })).toBe("working");
		// Its command was stopped, which the open chat hears first.
		expect(rowActivity(wakes, { ...open, goesOn: false })).toBe("finished");
	});

	it("a quiet chat says how its job ended, and a cut off one that it was cut off", () => {
		expect(rowWord(row({ ended: null, card: "unchecked" }))).toBe("Done, not checked");
		expect(rowWord(row({ ended: null, card: "done" }))).toBe("Done");
		expect(rowWord(row({ ended: "cut_off", card: "done" }))).toBe("Cut off");
	});

	it("bound overlay does not leak onto another row", () => {
		const other = row({ sessionId: "other", state: "running", busy: false });
		expect(
			rowActivity(other, {
				sessionId: "abc12345-0000-0000-0000-000000000000",
				turnState: "running",
				awaitingFirstToken: false,
			}),
		).toBe("finished");
	});
});

describe("rowTitle cap", () => {
	it("caps display titles at 20 characters", () => {
		expect(ROW_TITLE_MAX_LEN).toBe(20);
		const long = row({ title: "abcdefghijklmnopqrstuvwxyz" });
		expect(rowTitleFull(long)).toBe("abcdefghijklmnopqrstuvwxyz");
		expect(rowTitle(long)).toBe("abcdefghijklmnopqrstuvwxyz".slice(0, 20) + "…");
		expect(rowTitle(long).length).toBe(21);
	});

	it("leaves short titles alone and calls an unnamed chat New chat", () => {
		expect(rowTitle(row({ title: "Fix the rail titles" }))).toBe("Fix the rail titles");
		expect(rowTitle(row({ title: null }))).toBe("New chat");
		expect(rowTitleFull(row({ title: "  Named  " }))).toBe("Named");
	});
});
