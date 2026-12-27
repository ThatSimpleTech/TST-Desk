// @vitest-environment jsdom
//
// TD-5537: Advanced options stay as the person left them, a finished one-off
// says Done and can be run again, and a refused job is explained beside the
// field, with what was typed still there.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, tick, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion, JobEntry, SaveJob } from "./protocol";

const mocks = vi.hoisted(() => ({
	handler: null as ((e: DaemonEventUnion) => void) | null,
	sent: [] as ClientMessageUnion[],
}));

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handler = handler;
		return () => {
			mocks.handler = null;
		};
	},
	sendToDaemon: (msg: ClientMessageUnion) => {
		mocks.sent.push(msg);
		return true;
	},
}));

vi.mock("./sessions.svelte.js", () => ({ selectRow: vi.fn(), sessions: { rows: [] } }));

import ScheduledPane from "./components/ScheduledPane.svelte";
import { claimedInline } from "./inline-errors";
import { jobMeta } from "./scheduled";
import { resetScheduled, startScheduled } from "./scheduled.svelte.js";

let app: ReturnType<typeof mount> | null = null;

function job(over: Partial<JobEntry> & Pick<JobEntry, "id">): JobEntry {
	return {
		workspace: "/ws/proj",
		instruction: "summarize the inbox",
		cadence: "every 1 hour",
		next_run: "2026-08-24T12:45:00+00:00",
		deliver_to: "window",
		paused: false,
		running: false,
		last_run: null,
		last_status: null,
		last_summary: null,
		last_session_id: null,
		...over,
	} as JobEntry;
}

/** How the engine keeps a one-off that has run: parked, with no time left. */
function spent(over: Partial<JobEntry> & Pick<JobEntry, "id">): JobEntry {
	return job({
		cadence: null,
		next_run: null,
		paused: true,
		last_run: "2026-08-24T12:45:00+00:00",
		last_status: "ok",
		...over,
	});
}

async function emit(event: DaemonEventUnion): Promise<void> {
	mocks.handler?.(event);
	await tick();
	await tick();
}

const list = (jobs: JobEntry[]) => emit({ type: "job_list", seq: 1, jobs, restorable: [] });

function button(name: string, within: ParentNode = document): HTMLButtonElement | undefined {
	return [...within.querySelectorAll("button")].find((b) => b.textContent?.trim() === name);
}

/** The control a visible label names. */
function field(label: string): HTMLInputElement | HTMLTextAreaElement {
	const found = [...document.querySelectorAll(".form-col label")].find(
		(l) => l.querySelector("span")?.textContent?.trim() === label,
	);
	const control = found?.querySelector<HTMLInputElement | HTMLTextAreaElement>("input, textarea, select");
	if (!control) throw new Error(`no field ${label}`);
	return control;
}

async function type(label: string, value: string): Promise<void> {
	const control = field(label);
	control.value = value;
	control.dispatchEvent(new Event("input", { bubbles: true }));
	await tick();
}

function advanced(): HTMLDetailsElement {
	return document.querySelector("details.advanced-fold") as HTMLDetailsElement;
}

async function toggleAdvanced(open: boolean): Promise<void> {
	advanced().open = open;
	advanced().dispatchEvent(new Event("toggle"));
	await tick();
}

beforeEach(async () => {
	mocks.sent = [];
	resetScheduled();
	startScheduled();
	app = mount(ScheduledPane, { target: document.body });
	await tick();
});

afterEach(() => {
	if (app !== null) void unmount(app);
	document.body.innerHTML = "";
	resetScheduled();
});

const lastSave = () => mocks.sent.filter((m): m is SaveJob => m.type === "save_job").at(-1);

describe("an edit form that was open while its one-off ran", () => {
	const due = "2026-08-24T12:45:00+00:00";

	async function openThenRun(): Promise<void> {
		await list([job({ id: "once", cadence: null, next_run: due, running: true })]);
		button("Edit")?.click();
		await tick();
		await list([spent({ id: "once" })]);
	}

	it("does not run it again for a change in the wording", async () => {
		await openThenRun();
		await type("Instruction", "summarize both inboxes");
		button("Save")?.click();
		expect(lastSave()).toMatchObject({ instruction: "summarize both inboxes", cadence: "", paused: true });
		expect(lastSave()).not.toHaveProperty("next_run");
	});

	it("runs it at a new time", async () => {
		await openThenRun();
		await type("Next run", "2026-12-25 09:00");
		button("Save")?.click();
		expect(lastSave()).toMatchObject({ next_run: "2026-12-25 09:00", paused: false });
	});

	// The engine stores the end of a run before it tells the window, so the
	// row can still show the old time.
	it("leaves a time nobody changed to the engine", async () => {
		await list([job({ id: "once", cadence: null, next_run: due })]);
		button("Edit")?.click();
		await tick();
		await type("Instruction", "summarize both inboxes");
		button("Save")?.click();
		expect(lastSave()).not.toHaveProperty("next_run");
	});
});

describe("Advanced options", () => {
	it("stays open while the rest of the form is filled in", async () => {
		await toggleAdvanced(true);
		await type("Instruction", "s");
		expect(advanced().open).toBe(true);
		await type("Next run", "2026-12-25 09:00");
		await type("Next run", "");
		expect(advanced().open).toBe(true);
	});

	it("opens by itself for a job that has something in it, and stays closed when closed", async () => {
		await list([job({ id: "plain" }), job({ id: "late", grace: 3600 })]);
		expect(advanced().open).toBe(false);
		button("Edit", document.querySelectorAll(".card")[1])?.click();
		await tick();
		expect(advanced().open).toBe(true);
		await toggleAdvanced(false);
		await type("Instruction", "another");
		expect(advanced().open).toBe(false);
	});
});

describe("a one-off that has run", () => {
	it("reads Done, has no Resume, and can be run again", async () => {
		await list([job({ id: "live" }), spent({ id: "done", instruction: "remind me" })]);
		const finished = document.querySelector("details.finished") as HTMLDetailsElement;
		expect(finished.open).toBe(false);
		expect(finished.querySelector("summary")?.textContent?.trim()).toBe("Finished (1)");
		expect(finished.textContent).toContain("Done · window");
		expect(finished.textContent).not.toContain("Paused");
		expect(button("Resume", finished)).toBeUndefined();
		finished.open = true;
		finished.dispatchEvent(new Event("toggle"));
		button("Run again", finished)?.click();
		expect(mocks.sent.at(-1)).toEqual({ type: "run_job", job_id: "done" });
		// While it runs again it is among the live jobs, still with nothing to resume.
		await list([job({ id: "live" }), spent({ id: "done", running: true })]);
		expect(document.querySelector("details.finished")).toBeNull();
		expect(document.querySelectorAll(".list-col .card")).toHaveLength(2);
		expect(button("Resume")).toBeUndefined();
		// The group it was opened in is still open when it comes back.
		await list([job({ id: "live" }), spent({ id: "done" })]);
		expect((document.querySelector("details.finished") as HTMLDetailsElement).open).toBe(true);
	});

	it("does not call a run that failed or waits for an answer Done", async () => {
		expect(jobMeta(spent({ id: "a", last_status: "failed" }))).toBe("Failed · window");
		expect(jobMeta(spent({ id: "b", last_status: "waiting" }))).toBe("Waiting for approval · window");
		await list([spent({ id: "b", last_status: "waiting" })]);
		expect(document.querySelector("details.finished")).toBeNull();
	});

	it("keeps one that did not do its work in sight, out of the closed group", async () => {
		const needsYou = spent({ id: "c", last_outcome: "needs_you" });
		expect(jobMeta(needsYou)).toBe("Needs you · window");
		await list([
			spent({ id: "a", last_status: "failed" }),
			spent({ id: "b", last_status: "missed" }),
			needsYou,
		]);
		expect(document.querySelector("details.finished")).toBeNull();
		expect(document.querySelectorAll(".list-col > .list .card")).toHaveLength(3);
		expect(button("Resume")).toBeUndefined();
	});

	it("leaves a paused job as it was", async () => {
		await list([job({ id: "p", paused: true }), job({ id: "o", cadence: null, paused: true })]);
		expect(document.querySelectorAll(".list-col .card")).toHaveLength(2);
		expect([...document.querySelectorAll("button")].filter((b) => b.textContent?.trim() === "Resume")).toHaveLength(2);
		expect(document.body.textContent).toContain("Paused");
	});

	it("is scheduled again, not paused, when it is given a new date", async () => {
		await list([spent({ id: "done" })]);
		button("Edit")?.click();
		await tick();
		await type("Next run", "2026-12-25T09:00");
		button("Save")?.click();
		const save = mocks.sent.findLast((m): m is SaveJob => m.type === "save_job");
		expect(save?.paused).toBe(false);
	});
});

describe("a job the engine refuses", () => {
	const refused = {
		type: "error",
		seq: 2,
		code: "job_invalid",
		message: "Next run: must be a date and time, such as 2026-12-25 09:00",
		in_reply_to: "save_job",
		fields: { next_run: "Must be a date and time, such as 2026-12-25 09:00" },
	} as DaemonEventUnion;

	it("is explained beside the field, with the text kept and the cursor in it", async () => {
		await type("Instruction", "water the plants");
		await type("Next run", "tomorrow-ish");
		await toggleAdvanced(false);
		button("Create")?.click();
		await emit(refused);
		const input = field("Next run");
		expect(input.value).toBe("tomorrow-ish");
		expect(field("Instruction").value).toBe("water the plants");
		// The part it is in opens, or the words would be out of sight.
		expect(advanced().open).toBe(true);
		const words = document.getElementById(input.getAttribute("aria-describedby") ?? "");
		expect(words?.textContent).toBe("Must be a date and time, such as 2026-12-25 09:00");
		expect(words?.getAttribute("role")).toBe("alert");
		expect(input.getAttribute("aria-invalid")).toBe("true");
		expect(document.activeElement).toBe(input);
		// Said once: no second copy at the bottom and no pop-up.
		expect(document.querySelectorAll(".form-col [role=alert]")).toHaveLength(1);
		expect(claimedInline(refused)).toBe(true);
		// Typing in it takes the words away.
		await type("Next run", "2026-12-25 09:00");
		expect(document.querySelectorAll(".form-col [role=alert]")).toHaveLength(0);
	});

	it("still says why when no field is named", async () => {
		const plain = { type: "error", seq: 3, code: "job_invalid", message: "No such thing" } as DaemonEventUnion;
		button("Create")?.click();
		await emit(plain);
		expect(document.querySelector(".form-col [role=alert]")?.textContent).toBe("No such thing");
		expect(claimedInline(plain)).toBe(true);
	});
});
