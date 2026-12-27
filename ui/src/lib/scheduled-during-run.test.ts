// @vitest-environment jsdom
//
// TD-5533: one click on Create is one job, a running job has a Stop, and a
// deleted one can be brought back.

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
import { resetScheduled, setDraftField, startScheduled } from "./scheduled.svelte.js";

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

async function list(jobs: JobEntry[], restorable: string[] = []): Promise<void> {
	mocks.handler?.({ type: "job_list", seq: 1, jobs, restorable });
	await tick();
}

function button(name: string): HTMLButtonElement {
	const found = [...document.querySelectorAll("button")].find((b) => b.textContent?.trim() === name);
	if (found === undefined) throw new Error(`no button ${name}`);
	return found;
}

function has(name: string): boolean {
	return [...document.querySelectorAll("button")].some((b) => b.textContent?.trim() === name);
}

/** The nth press of a quick series, as the browser counts them. */
function click(name: string, nth = 1): void {
	button(name).dispatchEvent(new MouseEvent("click", { bubbles: true, detail: nth }));
}

const saves = () => mocks.sent.filter((m): m is SaveJob => m.type === "save_job");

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

describe("Create", () => {
	beforeEach(async () => {
		setDraftField("workspace", "/ws/proj");
		setDraftField("instruction", "summarize the inbox");
		setDraftField("cadence", "every 1 hour");
		await tick();
	});

	it("sends one job for two quick clicks, before or after the reply", async () => {
		click("Create");
		click("Create", 2);
		expect(saves()).toHaveLength(1);
		await list([job({ id: saves()[0].id ?? "" })]);
		// The second click can also land after a quick reply emptied the form.
		click("Create", 2);
		expect(saves()).toHaveLength(1);
	});

	it("names the job, so the same form sent again is the same job", async () => {
		click("Create");
		// No answer yet, or it was lost: a slower second press names the same job.
		click("Create");
		expect(saves()[0].id).toMatch(/^[0-9a-f-]{36}$/);
		expect(saves()[1].id).toBe(saves()[0].id);
		await list([job({ id: saves()[0].id ?? "" })]);
		expect(document.querySelectorAll("textarea")[1].value).toBe("");
		setDraftField("instruction", "another");
		click("Create");
		expect(saves()[2].id).not.toBe(saves()[0].id);
	});

	it("keeps the form when the list that arrives is not the answer to it", async () => {
		click("Create");
		await list([job({ id: "other", running: true })]);
		expect(document.querySelectorAll("textarea")[1].value).toBe("summarize the inbox");
	});
});

describe("a running job", () => {
	it("says Running and can be stopped, whoever started it", async () => {
		await list([job({ id: "a" })]);
		expect(has("Stop")).toBe(false);
		await list([job({ id: "a", running: true })]);
		expect(document.querySelector(".card-run")?.textContent).toBe("Running…");
		click("Stop");
		expect(mocks.sent.at(-1)).toEqual({ type: "stop_job", job_id: "a" });
		await list([job({ id: "a", running: true, stopping: true })]);
		expect(document.querySelector(".card-run")?.textContent).toBe("Stopping…");
		expect(button("Stop").disabled).toBe(true);
	});
});

describe("a deleted job", () => {
	it("can be brought back until the engine has let it go", async () => {
		await list([job({ id: "a" }), job({ id: "b", instruction: "water the plants" })]);
		click("Delete");
		await list([job({ id: "b", instruction: "water the plants" })], ["a"]);
		const notice = document.querySelector("[role=status]");
		expect(notice?.textContent).toContain("Deleted “summarize the inbox”");
		click("Undo");
		expect(mocks.sent.at(-1)).toEqual({ type: "restore_job", job_id: "a" });
		await list([job({ id: "a" }), job({ id: "b" })]);
		expect(has("Undo")).toBe(false);
		click("Delete");
		await list([job({ id: "b" })], ["a"]);
		expect(has("Undo")).toBe(true);
		await list([job({ id: "b" })]);
		expect(has("Undo")).toBe(false);
	});

	it("offers no Undo for one deleted in another window, and the line can be closed", async () => {
		await list([job({ id: "a" })], ["elsewhere"]);
		expect(has("Undo")).toBe(false);
		click("Delete");
		await list([], ["elsewhere", "a"]);
		document.querySelector<HTMLButtonElement>('[aria-label="Dismiss"]')?.click();
		await tick();
		expect(has("Undo")).toBe(false);
	});
});
