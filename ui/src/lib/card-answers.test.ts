// @vitest-environment jsdom
//
// TD-5611: what a person has set on a card that waits stays theirs until they
// change it: over another view, another chat, a restart of the window and a
// second window. What came later is never allowed along with it, and a press
// that was meant for what stood there before does nothing.

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { HeldAsk } from "./protocol";
import fixtures from "./protocol-fixtures.json";

const connection = vi.hoisted(() => ({
	handlers: new Set<(event: unknown) => void>(),
	sent: [] as Record<string, unknown>[],
	up: true,
}));

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	onDaemonEvent: (handler: (event: unknown) => void) => {
		connection.handlers.add(handler);
		return () => connection.handlers.delete(handler);
	},
	onEvent: () => () => {},
	sendToDaemon: (msg: Record<string, unknown>) => {
		if (!connection.up) return false;
		connection.sent.push(msg);
		return true;
	},
}));

const [PUBLISH, DATABASE] = fixtures.asks_waiting.asks as unknown as HeldAsk[];
const call = (id: string, command: string): HeldAsk => ({ ...PUBLISH, id, summary: `Run \`${command}\``, arguments: { command } });
const PUSH = call("tc-push", "git push --force");
const TAG = call("tc-tag", "git tag v1");

/** One window: its own copy of every store, over the storage of the computer. */
class Window {
	page = document.createElement("main");
	close: () => void = () => {};
	flush!: () => void;
	bind!: (chat: string | null) => void;
	view!: (surface: string) => void;

	static async open(chat = "s1"): Promise<Window> {
		vi.resetModules();
		const own = new Window();
		const { flushSync, mount, unmount } = await import("svelte");
		const bars = await Promise.all([
			import("./components/ApprovalBar.svelte"),
			import("./components/QuestionBar.svelte"),
			import("./components/PlanReviewBar.svelte"),
			import("./components/HeldAsksBar.svelte"),
			import("./components/SteeringProposalBar.svelte"),
			import("./components/ScheduleProposalBar.svelte"),
			import("./components/MemoryProposalBar.svelte"),
		]);
		const binds = [
			(await import("./approval-store.svelte.js")).bindApprovals,
			(await import("./question-store.svelte.js")).bindQuestions,
			(await import("./plan-review-store.svelte.js")).bindPlanReviews,
			(await import("./held-asks-store.svelte.js")).bindHeldAsks,
			(await import("./steering-proposal-store.svelte.js")).bindSteeringProposal,
			(await import("./schedule-proposal-store.svelte.js")).bindScheduleProposal,
			(await import("./memory-proposal-store.svelte.js")).bindMemoryProposal,
		];
		const { projects } = await import("./projects.svelte.js");
		own.flush = () => flushSync();
		own.bind = (id) => {
			for (const bind of binds) bind(id);
			flushSync();
		};
		own.view = (surface) => {
			projects.surface = surface as typeof projects.surface;
			flushSync();
		};
		own.view("home");
		own.bind(chat);
		document.body.appendChild(own.page);
		const apps = bars.map((bar) => mount(bar.default, { target: own.page }));
		flushSync();
		own.close = () => {
			for (const app of apps) unmount(app);
			own.page.remove();
			own.close = () => {};
		};
		windows.push(own);
		return own;
	}

	part(name: string): HTMLElement[] {
		return [...this.page.querySelectorAll<HTMLElement>(`[data-part~="${name}"]`)];
	}

	button(label: string, row?: HTMLElement): HTMLButtonElement {
		const found = [...(row ?? this.page).querySelectorAll<HTMLButtonElement>("button")].find((b) => words(b) === label);
		expect(found, `the button "${label}" among: ${[...this.page.querySelectorAll("button")].map(words).join(" | ")}`).toBeDefined();
		return found!;
	}

	/** The row of the list for a command. */
	row(of: HeldAsk): HTMLElement {
		const found = this.part("asks-row").find((row) => words(row).includes(of.summary));
		expect(found, of.summary).toBeDefined();
		return found!;
	}

	press(target: HTMLElement, after = 10_000): void {
		touch(target, after);
		this.flush();
	}

	type(field: string, text: string): void {
		const box = this.part(field)[0] as HTMLInputElement | HTMLTextAreaElement;
		box.value = text;
		box.dispatchEvent(new Event("input", { bubbles: true }));
		this.flush();
	}

	go(): HTMLButtonElement {
		return this.part("asks-card")[0].querySelector<HTMLButtonElement>('[data-part~="question-send"]')!;
	}
}

let windows: Window[] = [];
const words = (el: Element): string => (el.textContent ?? "").replace(/\s+/g, " ").trim();

/** Each press on a spot of its own: a second one on the same spot at once is a
 *  double press (several-cards.test.ts). */
let nextSpot = 0;

/** A tap, *after* ms from now by the event's own clock. */
function touch(target: HTMLElement, after: number, spot = (nextSpot += 100)): void {
	const at = performance.now() + after;
	for (const type of ["pointerdown", "click"]) {
		const event = new MouseEvent(type, { bubbles: true, cancelable: true, detail: 1, clientX: spot, clientY: spot });
		Object.defineProperty(event, "timeStamp", { value: at });
		target.dispatchEvent(event);
	}
}

function come(event: Record<string, unknown>): void {
	for (const handler of [...connection.handlers]) handler({ session_id: "s1", seq: 1, ...event });
	for (const each of windows) each.flush();
}

const waits = (...asks: HeldAsk[]): void => come({ type: "asks_waiting", asks });

/** What a browser tells the other windows of the computer after a write. */
function tellOthers(): void {
	for (const key of Object.keys(localStorage)) {
		window.dispatchEvent(new StorageEvent("storage", { key, newValue: localStorage.getItem(key), storageArea: localStorage }));
	}
	for (const each of windows) each.flush();
}

// The first window reads every file of the cards: longer than a test may take
// on a busy computer.
beforeAll(async () => {
	(await Window.open()).close();
	windows = [];
}, 60_000);

beforeEach(() => {
	localStorage.clear();
	connection.sent.length = 0;
	connection.up = true;
	connection.handlers.clear();
});

afterEach(() => {
	for (const each of windows) each.close();
	windows = [];
});

/** Ways to leave a card and come back to it. *again* is what the engine sends
 *  when the chat is opened. */
const LEAVES: [string, (from: Window, again: () => void) => Promise<Window>][] = [
	["another view and back", async (from) => {
		from.view("projects");
		from.view("home");
		return from;
	}],
	["another chat and back", async (from, again) => {
		from.bind("s2");
		from.bind("s1");
		again();
		return from;
	}],
	["a restart of the window", async (from, again) => {
		from.close();
		windows = [];
		connection.handlers.clear();
		const next = await Window.open();
		again();
		return next;
	}],
];

describe.each(LEAVES)("after %s", (_name, leave) => {
	it("a No on the list is still a No", async () => {
		let own = await Window.open();
		waits(PUBLISH, PUSH);
		own.press(own.button("No", own.row(PUSH)));
		expect(words(own.go())).toBe("Allow 1, refuse 1, go on");
		own = await leave(own, () => waits(PUBLISH, PUSH));
		expect(own.button("No", own.row(PUSH)).getAttribute("aria-pressed")).toBe("true");
		own.press(own.go());
		expect(connection.sent).toMatchObject([{ type: "answer_held_asks", allow: ["tc-1"], deny: ["tc-push"] }]);
	});

	it("the picks and the words for a question on the list are still there", async () => {
		let own = await Window.open();
		waits(DATABASE);
		own.type("question-own", "The one we have");
		own = await leave(own, () => waits(DATABASE));
		own.press(own.go());
		expect(connection.sent).toMatchObject([{ answers: { "tc-q": [{ selected: [], text: "The one we have" }] } }]);
	});

	it("what came meanwhile is on the list and not allowed", async () => {
		let own = await Window.open();
		waits(PUBLISH);
		own.press(own.button("No"));
		own = await leave(own, () => {});
		waits(PUBLISH, PUSH);
		for (const label of ["Allow", "No"]) expect(own.button(label, own.row(PUSH)).getAttribute("aria-pressed"), label).toBe("false");
		own.press(own.go());
		expect(connection.sent).toMatchObject([{ allow: [], deny: ["tc-1"] }]);
	});

	it("a request keeps its note and its tick, and the button what they made of it", async () => {
		const request = { type: "approval_request", tool_call_id: "a1", tool_name: "shell", arguments: { command: "npm test" }, decision_class: "B", summary: "Run `npm test`", reason: "", proposed_always_allow: { tool: "shell", pattern: "npm test" } };
		let own = await Window.open();
		come(request);
		own.type("approval-note", "Not in this folder");
		const tick = own.part("approval-remember")[0]?.querySelector("input");
		tick?.click();
		own.flush();
		const label = words(own.part("approval-approve")[0]);
		own = await leave(own, () => come(request));
		expect((own.part("approval-note")[0] as HTMLInputElement).value).toBe("Not in this folder");
		expect(label).toContain("Always allow");
		expect(words(own.part("approval-approve")[0])).toBe(label);
	});

	it("a plan the person changed is still the changed one", async () => {
		const review = { type: "plan_review", tool_call_id: "p1", plan: "1. Delete the folder" };
		let own = await Window.open();
		come(review);
		own.press(own.button("Edit plan"));
		own.type("plan-review-editor", "1. Move the folder");
		own.type("plan-review-note", "Keep the files");
		own = await leave(own, () => come(review));
		own.press(own.button("Approve edited plan"));
		expect(connection.sent).toMatchObject([{ type: "review_plan", plan: "1. Move the folder", feedback: "Keep the files" }]);
	});

	it("a question keeps its picks", async () => {
		const [first] = DATABASE.questions;
		const asked = { type: "question_request", tool_call_id: "q1", questions: [first, { ...first, question: "And for the tests?" }] };
		let own = await Window.open();
		come(asked);
		own.press(own.button("SQLite"));
		own = await leave(own, () => come(asked));
		expect(own.button("SQLite").getAttribute("aria-pressed")).toBe("true");
	});

	it("a proposal the person changed is still the changed one", async () => {
		const { steering_proposal: steering, schedule_proposal: schedule, memory_proposal: memory } = fixtures;
		for (const [proposal, card, field] of [
			[steering, "steering-card", "steering-editor"],
			[schedule, "schedule-card", "field"],
			[memory, "memory-card", "memory-card-editor"],
		] as const) {
			const sent = connection.sent.length;
			let own = await Window.open();
			come({ ...proposal, session_id: "s1" });
			if (proposal !== memory) own.press(own.button("Edit"));
			own.type(field, "Say please");
			own = await leave(own, () => come({ ...proposal, session_id: "s1" }));
			own.press(own.part(card)[0].querySelector<HTMLElement>('[data-part~="button-primary"]')!);
			expect(JSON.stringify(connection.sent.slice(sent)), card).toContain("Say please");
			own.close();
			windows = [];
			connection.handlers.clear();
		}
	});
});

describe("the list while it stands open", () => {
	it("one more thing on it has no answer, and the button does not take it along", async () => {
		const own = await Window.open();
		waits(PUBLISH);
		waits(PUBLISH, PUSH);
		expect(words(own.go())).toBe("Allow 1 and go on");
		expect(words(own.part("asks-card")[0])).toContain("The list has changed: 1 new.");
		expect(words(own.part("asks-card")[0])).toContain("1 thing has no answer yet and stays on the list.");
		own.press(own.go());
		expect(connection.sent).toMatchObject([{ allow: ["tc-1"], deny: [] }]);
	});

	it("a press that was on its way when the list changed does nothing; the next one counts", async () => {
		const own = await Window.open();
		waits(PUBLISH, TAG);
		waits(PUBLISH, TAG, PUSH);
		own.press(own.go(), 200);
		expect(connection.sent).toEqual([]);
		own.press(own.go(), 900);
		expect(connection.sent).toMatchObject([{ allow: ["tc-1", "tc-tag"], deny: [] }]);
	});

	it("a row that comes into view holds a press only when the button takes it along", async () => {
		let below = "";
		const looks: (() => void)[] = [];
		const more = (): void => {
			below = "";
			for (const look of [...looks]) look();
		};
		vi.stubGlobal("ResizeObserver", class {
			constructor(look: () => void) {
				looks.push(look);
			}
			observe(): void {}
			unobserve(): void {}
			disconnect(): void {}
		});
		const at = vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
			const top = below !== "" && words(this).includes(below) && this.matches(".top") ? 5000 : 0;
			return { top, bottom: top + 20, height: 20, left: 0, right: 0 } as DOMRect;
		});
		try {
			below = TAG.summary;
			const own = await Window.open();
			waits(PUBLISH, TAG);
			expect(words(own.go())).toBe("Allow 1 and go on");
			more();
			own.flush();
			expect(words(own.go())).toBe("Allow 2 and go on");
			own.press(own.go(), 200);
			expect(connection.sent).toEqual([]);

			below = PUSH.summary;
			waits(PUBLISH, TAG, PUSH);
			const now = vi.spyOn(performance, "now").mockReturnValue(performance.now() + 5000);
			own.press(own.button("No", own.row(TAG)), 0);
			more();
			own.press(own.go(), 100);
			now.mockRestore();
			expect(connection.sent).toMatchObject([{ allow: ["tc-1"], deny: ["tc-tag"] }]);
		} finally {
			at.mockRestore();
			vi.unstubAllGlobals();
		}
	});

	it("a finger that came down before the change has not read it, however long it stays", async () => {
		const own = await Window.open();
		waits(PUBLISH);
		const at = performance.now();
		const down = new MouseEvent("pointerdown", { bubbles: true, detail: 0 });
		Object.defineProperty(down, "timeStamp", { value: at });
		own.go().dispatchEvent(down);
		waits(PUBLISH, PUSH);
		const up = new MouseEvent("click", { bubbles: true, cancelable: true, detail: 1 });
		Object.defineProperty(up, "timeStamp", { value: at + 3000 });
		own.go().dispatchEvent(up);
		expect(connection.sent).toEqual([]);
	});

	it("a thing that was answered elsewhere goes, and the others keep their No", async () => {
		const own = await Window.open();
		waits(PUBLISH, PUSH, TAG);
		own.press(own.button("No", own.row(PUSH)));
		own.press(own.button("No", own.row(TAG)));
		waits(PUSH, TAG);
		expect(words(own.go())).toBe("Refuse 2 and go on");
		expect(words(own.part("asks-card")[0])).toContain("The list has changed: 1 no longer waits.");
		own.press(own.go());
		expect(connection.sent).toMatchObject([{ allow: [], deny: ["tc-push", "tc-tag"] }]);
	});

	it("another call under an id that was allowed has no answer", async () => {
		const own = await Window.open();
		waits(PUBLISH, TAG);
		waits(PUBLISH, { ...PUSH, id: "tc-tag" });
		own.press(own.go());
		expect(connection.sent).toMatchObject([{ allow: ["tc-1"], deny: [] }]);
	});

	it("what is left after an answer asks for one of its own", async () => {
		const own = await Window.open();
		waits(PUBLISH);
		waits(PUBLISH, PUSH);
		own.press(own.go());
		waits(PUSH);
		expect(own.go().disabled).toBe(true);
		own.press(own.button("Allow"));
		own.press(own.go());
		expect(connection.sent[1]).toMatchObject({ allow: ["tc-push"], deny: [] });
	});

	it("a double press answers once, and never what comes after", async () => {
		const own = await Window.open();
		waits(PUBLISH);
		touch(own.go(), 0, -50);
		own.flush();
		waits(PUSH);
		touch(own.go(), 150, -52);
		own.flush();
		expect(connection.sent).toHaveLength(1);
		expect(connection.sent[0]).toMatchObject({ allow: ["tc-1"] });
	});

	it("a question that came later is left to the agent only when the person says so", async () => {
		const own = await Window.open();
		waits(PUBLISH);
		waits(PUBLISH, DATABASE);
		own.press(own.go());
		expect(connection.sent[0]).toMatchObject({ allow: ["tc-1"], answers: {} });
		waits(DATABASE);
		expect(own.go().disabled).toBe(true);
		own.press(own.button("Postgres"));
		own.press(own.button("Leave it to the agent"));
		expect(own.button("Postgres").getAttribute("aria-pressed")).toBe("false");
		own.press(own.go());
		expect(connection.sent[1]).toMatchObject({ allow: [], deny: ["tc-q"], answers: {} });
	});

	it("says in plain words that something was answered elsewhere", async () => {
		const own = await Window.open();
		waits(PUBLISH);
		own.press(own.go());
		come({ type: "error", code: "no_held_ask", message: "Nothing waits under 'tc-1' in this chat.", in_reply_to: "answer_held_asks" });
		const notice = words(own.page.querySelector('[role="alert"]')!);
		expect(notice).not.toContain("tc-1");
		expect(notice).toContain("answered meanwhile");
	});
});

describe("two windows of one computer", () => {
	it("a No in one is a No in the other, which does not take a press for before", async () => {
		const [first, second] = [await Window.open(), await Window.open()];
		waits(PUBLISH, PUSH);
		first.press(first.button("No", first.row(PUSH)));
		tellOthers();
		expect(words(second.go())).toBe("Allow 1, refuse 1, go on");
		expect(words(second.part("asks-card")[0])).toContain("changed in another window");
		second.press(second.go(), 100);
		expect(connection.sent).toEqual([]);
		second.press(second.go());
		expect(connection.sent).toMatchObject([{ allow: ["tc-1"], deny: ["tc-push"] }]);
	});

	it("a window opened after the No has it too", async () => {
		const first = await Window.open();
		waits(PUBLISH, PUSH);
		first.press(first.button("No", first.row(PUSH)));
		const second = await Window.open();
		waits(PUBLISH, PUSH);
		expect(words(second.go())).toBe("Allow 1, refuse 1, go on");
	});
});

describe("what is kept", () => {
	it("is nothing once the cards are answered", async () => {
		const own = await Window.open();
		waits(PUBLISH, PUSH);
		own.press(own.button("No", own.row(PUSH)));
		waits();
		come({ type: "plan_review", tool_call_id: "p1", plan: "1. One" });
		own.type("plan-review-note", "Two");
		come({ type: "plan_reviewed", tool_call_id: "p1" });
		come({ type: "approval_request", tool_call_id: "a1", tool_name: "shell", arguments: {}, decision_class: "B", summary: "Run", reason: "" });
		own.type("approval-note", "No");
		own.press(own.part("approval-deny")[0]);
		come({ type: "tool_result", tool_call_id: "a1" });
		expect(Object.keys(localStorage).filter((key) => key.startsWith("tst.answers."))).toEqual([]);
	});

	it("does for one window what storage would when there is none", async () => {
		const own = await Window.open();
		const full = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
			throw new DOMException("full", "QuotaExceededError");
		});
		try {
			waits(PUBLISH, PUSH);
			own.press(own.button("No", own.row(PUSH)));
			own.view("projects");
			own.view("home");
			expect(words(own.go())).toBe("Allow 1, refuse 1, go on");
		} finally {
			full.mockRestore();
		}
	});
});
