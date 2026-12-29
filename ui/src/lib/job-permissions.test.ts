// @vitest-environment jsdom
//
// TD-5586: whether a scheduled job asks: in its form, and on the
// card of a job the agent proposed, where it takes the place of the tick that
// only said whether the job follows the switch for all chats (TD-5263).

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, tick, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion, JobEntry, SaveJob } from "./protocol";

const mocks = vi.hoisted(() => ({
	handler: null as ((e: DaemonEventUnion) => void) | null,
	sent: [] as ClientMessageUnion[],
	desktop: true,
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
vi.mock("./sessions.svelte.js", () => ({ selectRow: () => {}, sessions: { rows: [] } }));
vi.mock("./open-file", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	isTauri: () => mocks.desktop,
}));

import ScheduledPane from "./components/ScheduledPane.svelte";
import { FREE_LINE } from "./chat-permissions";
import { choiceFields, endsFree, jobChoice, mayAsk, shownChoice } from "./job-permissions";
import { jobMeta } from "./scheduled";
import { resetScheduled, scheduled, startScheduled } from "./scheduled.svelte.js";
import { resetSettings, settings } from "./settings.svelte.js";

let app: ReturnType<typeof mount> | null = null;

function job(over: Partial<JobEntry> = {}): JobEntry {
	return {
		id: "j1",
		workspace: "/ws/proj",
		instruction: "Morning brief",
		cadence: "every 1 day",
		next_run: "2026-10-02T04:00:00+00:00",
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

async function open(...jobs: JobEntry[]): Promise<void> {
	mocks.handler!({ type: "job_list", jobs, seq: 1 } as unknown as DaemonEventUnion);
	await tick();
}

function select(): HTMLSelectElement | null {
	return document.querySelector<HTMLSelectElement>('[data-part~="job-permissions"]');
}

/** The form's own: the card of an agent's job has one too. */
function inForm(): HTMLSelectElement {
	return document.querySelector<HTMLSelectElement>('[data-part~="scheduled-field"] [data-part~="job-permissions"]')!;
}

async function choose(value: string): Promise<void> {
	const el = select()!;
	el.value = value;
	el.dispatchEvent(new Event("change", { bubbles: true }));
	await tick();
}

async function press(name: string): Promise<void> {
	const found = [...document.querySelectorAll("button")].find(
		(el) => el.textContent?.trim() === name || el.getAttribute("aria-label")?.startsWith(name),
	);
	if (!found) throw new Error(`no button ${name}`);
	found.click();
	await tick();
}

async function fill(label: string, value: string): Promise<void> {
	const el = [...document.querySelectorAll("label")]
		.find((field) => field.querySelector("span")?.textContent === label)!
		.querySelector("textarea")!;
	el.value = value;
	el.dispatchEvent(new Event("input", { bubbles: true }));
	await tick();
}

function saves(): SaveJob[] {
	return mocks.sent.filter((msg): msg is SaveJob => msg.type === "save_job");
}

beforeEach(async () => {
	mocks.sent.length = 0;
	mocks.desktop = true;
	resetScheduled();
	resetSettings();
	settings.chatPermissions = true;
	startScheduled();
	app = mount(ScheduledPane, { target: document.body });
	await tick();
});

afterEach(async () => {
	if (app) await unmount(app);
	app = null;
	document.body.innerHTML = "";
	resetScheduled();
	resetSettings();
});

describe("what a job holds", () => {
	it("keeps the two switches of a job the agent proposed apart", () => {
		expect(jobChoice(job())).toBe("");
		expect(jobChoice(job({ permissions: "free" }))).toBe("free");
		expect(jobChoice(job({ origin: "agent" }))).toBe("ask");
		expect(jobChoice(job({ origin: "agent", allow_skip_all: true }))).toBe("");
		expect(jobChoice(job({ origin: "agent", permissions: "free" }))).toBe("free");
		expect(jobChoice(job({ origin: "agent", permissions: "at_end" }))).toBe("at_end");
	});

	it("shows the switch for all chats only on a job nobody chose for", () => {
		expect(shownChoice("", false)).toBe("ask");
		expect(shownChoice("", true)).toBe("all");
		expect(shownChoice("ask", true)).toBe("ask");
		expect(shownChoice("free", true)).toBe("free");
		expect(shownChoice("at_end", false)).toBe("at_end");
		expect(shownChoice("at_end", true)).toBe("all");
		expect(shownChoice("at_end", true, "agent")).toBe("at_end");
		expect(mayAsk("agent", true)).toBe(true);
		expect(mayAsk(undefined, true)).toBe(false);
	});

	it("touches the older switch only on a job the agent proposed", () => {
		expect(choiceFields("free")).toEqual({ permissions: "free" });
		expect(choiceFields("ask", "agent")).toEqual({ permissions: "ask", allow_skip_all: false });
		expect(choiceFields("free", "agent")).toEqual({ permissions: "free", allow_skip_all: true });
		expect(choiceFields("at_end")).toEqual({ permissions: "at_end" });
		expect(choiceFields("at_end", "agent")).toEqual({ permissions: "at_end", allow_skip_all: false });
	});

	it("says on the row that a job works freely", () => {
		expect(jobMeta(job({ permissions: "free" }), "UTC")).toContain("works freely");
		expect(jobMeta(job(), "UTC")).not.toContain("works freely");
		expect(jobMeta(job({ permissions: "at_end" }), "UTC")).toContain("asks at the end");
	});
});

describe("the job form", () => {
	async function edit(entry: JobEntry): Promise<void> {
		await open(entry);
		await press("Edit");
	}

	it("starts at the job's own choice and saves a change of it", async () => {
		await edit(job());
		expect(select()!.value).toBe("ask");
		await choose("free");
		expect(document.body.textContent).toContain(FREE_LINE);
		await press("Save");
		expect(saves()[0].permissions).toBe("free");
		expect(saves()[0].allow_skip_all).toBeUndefined();
	});

	it("sends nothing about it when only something else was changed", async () => {
		await edit(job({ permissions: "free" }));
		expect(select()!.value).toBe("free");
		await fill("Instruction", "Evening brief");
		await press("Save");
		expect(saves()[0].instruction).toBe("Evening brief");
		expect("permissions" in saves()[0]).toBe(false);
	});

	it("can ask at the end, and says what that does (TD-5593)", async () => {
		await edit(job());
		await choose("at_end");
		expect(document.body.textContent).toContain("A run does what it can, ends, and lists what it needs from you.");
		await press("Save");
		expect(saves()[0].permissions).toBe("at_end");
	});

	it("takes the choice back", async () => {
		await edit(job({ permissions: "free" }));
		await choose("ask");
		await press("Save");
		expect(saves()[0].permissions).toBe("ask");
	});

	it("says that all chats work freely while that switch is on", async () => {
		settings.skipAllApprovals = true;
		await edit(job());
		expect(select()!.value).toBe("all");
		expect(select()!.selectedOptions[0].textContent).toBe("Work freely (all chats)");
	});

	it("is not there with an engine that does not know it", async () => {
		settings.chatPermissions = false;
		await edit(job());
		expect(select()).toBeNull();
	});

	describe("on a phone that may not let a job work freely", () => {
		const says = (text: string) => document.body.textContent?.includes(text);
		const NOTE = "This phone may not let a job work freely, so with your change the job goes back to asking.";

		it("says before the save that other work puts the job back to asking", async () => {
			mocks.desktop = false;
			await edit(job({ permissions: "free" }));
			expect(select()!.value).toBe("free");
			expect(says(NOTE)).toBe(false);
			await fill("Instruction", "Evening brief");
			expect(select()!.value).toBe("ask");
			expect(says(NOTE)).toBe(true);
			expect(select()!.querySelector<HTMLOptionElement>('option[value="free"]')!.disabled).toBe(true);
			await fill("Instruction", "Morning brief");
			expect(select()!.value).toBe("free");
			expect(says(NOTE)).toBe(false);
		});

		it("says it for another folder too, and what the switch for all chats makes of it", async () => {
			mocks.desktop = false;
			settings.skipAllApprovals = true;
			await edit(job({ permissions: "free" }));
			scheduled.draft.workspace = "/ws/other";
			await tick();
			expect(select()!.value).toBe("all");
			expect(says("with your change the job follows the switch for all chats.")).toBe(true);
		});

		const TICK = "This phone may not let a job work freely, so with your change the job no longer follows the switch for all chats.";

		it("says it of an agent's job that follows the switch for all chats", async () => {
			mocks.desktop = false;
			settings.skipAllApprovals = true;
			await edit(job({ origin: "agent", allow_skip_all: true }));
			expect(inForm().value).toBe("all");
			expect(says(TICK)).toBe(false);
			await fill("Instruction", "Evening brief");
			expect(inForm().value).toBe("ask");
			expect(says(TICK)).toBe(true);
			await press("Save");
			expect("allow_skip_all" in saves()[0]).toBe(false);
		});

		it("says it before that switch is on, and not of a job without the tick", async () => {
			mocks.desktop = false;
			await edit(job({ origin: "agent", allow_skip_all: true }));
			await fill("Instruction", "Evening brief");
			expect(says(TICK)).toBe(true);
			const draft = { instruction: "Evening brief", workspace: "/ws/proj", permissions: "" as const };
			const ticked = job({ origin: "agent", allow_skip_all: true });
			expect(endsFree(draft, ticked, false)).toBe(true);
			expect(endsFree(draft, ticked, true)).toBe(false);
			expect(endsFree({ ...draft, permissions: "ask" }, ticked, false)).toBe(false);
			expect(endsFree({ ...draft, instruction: "Morning brief" }, ticked, false)).toBe(false);
			expect(endsFree({ ...draft, permissions: "ask" }, job({ origin: "agent" }), false)).toBe(false);
			expect(endsFree(draft, job(), false)).toBe(false);
		});

		it("says it of a job that asks at the end and has the tick, which goes on asking at the end", async () => {
			// The app never saves the two together, another program may.
			mocks.desktop = false;
			await edit(job({ origin: "agent", allow_skip_all: true, permissions: "at_end" }));
			await fill("Instruction", "Evening brief");
			expect(inForm().value).toBe("at_end");
			expect(says(TICK)).toBe(true);
		});

		it("says nothing when the phone may, at the computer, or about a job that asks", async () => {
			const draft = { instruction: "Evening brief", workspace: "/ws/proj", permissions: "free" as const };
			expect(endsFree(draft, job({ permissions: "free" }), false)).toBe(true);
			expect(endsFree(draft, job({ permissions: "free" }), true)).toBe(false);
			expect(endsFree({ ...draft, permissions: "at_end" }, job({ permissions: "free" }), false)).toBe(false);
			expect(endsFree({ ...draft, instruction: " Morning brief " }, job({ permissions: "free" }), false)).toBe(false);
			await edit(job({ permissions: "free" }));
			await fill("Instruction", "Evening brief");
			expect(select()!.value).toBe("free");
			expect(says(FREE_LINE)).toBe(true);
		});
	});

	it("does not let a phone without the permission choose Work freely", async () => {
		mocks.desktop = false;
		await edit(job());
		expect(select()!.querySelector<HTMLOptionElement>('option[value="free"]')!.disabled).toBe(true);
	});
});

describe("the card of a job the agent proposed", () => {
	it("has the choice in the place of the tick, and saves at once", async () => {
		await open(job({ origin: "agent" }));
		expect(document.body.textContent).not.toContain("Run without approval prompts");
		expect(select()!.value).toBe("ask");
		await choose("free");
		expect(saves()[0]).toMatchObject({ id: "j1", permissions: "free", allow_skip_all: true });
		expect(saves()[0].paused).toBe(false);
	});

	it("keeps asking under the switch for all chats, and can follow it", async () => {
		settings.skipAllApprovals = true;
		await open(job({ origin: "agent" }));
		expect(select()!.value).toBe("ask");
		await choose("all");
		expect(saves()[0]).toMatchObject({ permissions: "ask", allow_skip_all: true });
	});

	it("keeps the tick with an older engine", async () => {
		settings.chatPermissions = false;
		await open(job({ origin: "agent" }));
		expect(select()).toBeNull();
		expect(document.body.textContent).toContain("Run without approval prompts");
	});

	describe("on a phone that may not skip approvals", () => {
		const WHY = "Turning approvals off from a phone is off. Enable it in Settings → Phones and devices on the computer.";
		const said = () => document.querySelector('[data-part~="scheduled-card"]')!.textContent;
		const all = () => select()!.querySelector<HTMLOptionElement>('option[value="all"]')!;
		const box = () => document.querySelector<HTMLInputElement>('[data-part~="scheduled-card-tick"] input')!;

		beforeEach(() => {
			mocks.desktop = false;
			settings.skipAllApprovals = true;
		});

		it("can't have the job follow the switch for all chats, and says why", async () => {
			await open(job({ origin: "agent" }));
			expect(select()!.value).toBe("ask");
			expect(all().disabled).toBe(true);
			expect(said()).toContain(WHY);
		});

		it("can still take that away from it", async () => {
			await open(job({ origin: "agent", allow_skip_all: true }));
			expect(select()!.value).toBe("all");
			expect(all().disabled).toBe(false);
			expect(said()).not.toContain(WHY);
			await choose("ask");
			expect(saves()[0]).toMatchObject({ permissions: "ask", allow_skip_all: false });
		});

		it("has it in the form as well", async () => {
			await open(job({ origin: "agent" }));
			await press("Edit");
			expect(inForm().querySelector<HTMLOptionElement>('option[value="all"]')!.disabled).toBe(true);
			expect(document.body.textContent).toContain(WHY);
		});

		it("has the older tick off, with the reason, and lets go of one that is on", async () => {
			settings.chatPermissions = false;
			await open(job({ origin: "agent" }));
			expect([box().checked, box().disabled]).toEqual([false, true]);
			expect(said()).toContain(WHY);
			await open(job({ origin: "agent", allow_skip_all: true }));
			expect([box().checked, box().disabled]).toEqual([true, false]);
			expect(said()).not.toContain(WHY);
		});

		it.each([
			["the permission", () => (settings.phonePermissions = { approval_switches: { enabled: true, expires_at: null } })],
			["full trust", () => (settings.thisDeviceFullTrust = true)],
			["the computer itself", () => (mocks.desktop = true)],
		])("is open with %s", async (_, give) => {
			give();
			await open(job({ origin: "agent" }));
			expect(all().disabled).toBe(false);
			expect(said()).not.toContain(WHY);
			await choose("all");
			expect(saves()[0]).toMatchObject({ permissions: "ask", allow_skip_all: true });
			settings.chatPermissions = false;
			await tick();
			expect(box().disabled).toBe(false);
		});
	});
});
