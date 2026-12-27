// @vitest-environment jsdom
//
// TD-5567: where the list and the form (or the preview) do not fit beside each
// other, every look but Classic shows one of them at a time, with a way there
// and a way back. Which of the two fits is a matter for the styles; here it is
// the page the pane says it is on, and who turns it.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, tick, unmount, type Component } from "svelte";
import type { ArtifactEntry, ClientMessageUnion, DaemonEventUnion, JobEntry } from "./protocol";

const mocks = vi.hoisted(() => ({
	handlers: new Set<(e: DaemonEventUnion) => void>(),
	sent: [] as ClientMessageUnion[],
}));

vi.mock("./connection-status.svelte.js", async (original) => ({
	...(await original<typeof import("./connection-status.svelte.js")>()),
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handlers.add(handler);
		return () => mocks.handlers.delete(handler);
	},
	sendToDaemon: (msg: ClientMessageUnion) => {
		mocks.sent.push(msg);
		return true;
	},
}));

import ArtifactPane from "./components/ArtifactPane.svelte";
import ScheduledPane from "./components/ScheduledPane.svelte";
import { artifacts, bindArtifacts, resetArtifacts, startArtifacts } from "./artifacts.svelte.js";
import { goBack, pageStep } from "./back";
import { setLook } from "./looks/store.svelte.js";
import type { LookId } from "./looks/looks";
import { resetScheduled, scheduled, startScheduled } from "./scheduled.svelte.js";

const JOB: JobEntry = {
	id: "j1",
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
};
const FILES: ArtifactEntry[] = [
	{ artifact_id: "a", title: "First", mime: "text/plain", path: "a.txt" },
	{ artifact_id: "b", title: "Second", mime: "text/plain", path: "b.txt" },
];

let app: ReturnType<typeof mount> | null = null;

/** jsdom lays nothing out: `narrow` says which buttons the styles would show. */
function narrow(on: boolean): void {
	vi.spyOn(Element.prototype, "getClientRects").mockReturnValue((on ? [{}] : []) as unknown as DOMRectList);
}

async function show(pane: Component, look: LookId, part: string): Promise<HTMLElement> {
	setLook(look);
	app = mount(pane, { target: document.body });
	await tick();
	const root = document.querySelector<HTMLElement>(`[data-part="${part}"]`);
	if (root === null) throw new Error(`no ${part}`);
	return root;
}

function button(name: string): HTMLButtonElement {
	const found = [...document.querySelectorAll("button")].find((b) => b.textContent?.trim().startsWith(name));
	if (found === undefined) throw new Error(`no button ${name}`);
	return found;
}

async function press(name: string): Promise<void> {
	button(name).click();
	await tick();
	await tick();
}

function emit(event: unknown): void {
	for (const handler of mocks.handlers) handler(event as DaemonEventUnion);
}

beforeEach(() => {
	resetScheduled();
	resetArtifacts();
	startScheduled();
	startArtifacts();
	bindArtifacts("sess-1", null);
	emit({ type: "job_list", seq: 1, jobs: [JOB] });
	emit({ type: "artifact_list", seq: 1, session_id: "sess-1", artifacts: FILES });
});

afterEach(async () => {
	if (app !== null) await unmount(app);
	app = null;
	vi.restoreAllMocks();
	document.body.replaceChildren();
	resetScheduled();
	resetArtifacts();
	setLook("classic");
});

describe("Scheduled", () => {
	it("stays as it was in Classic: two columns and no button more", async () => {
		const pane = await show(ScheduledPane, "classic", "scheduled-pane");
		expect(pane.hasAttribute("data-page")).toBe(false);
		expect(document.querySelector("[data-page-turn]")).toBeNull();
	});

	it.each(["modern", "retro"] as const)("%s starts with the jobs, and goes to the form and back", async (look) => {
		narrow(true);
		const pane = await show(ScheduledPane, look, "scheduled-pane");
		expect(pane.dataset.page).toBe("list");
		await press("New job");
		expect(pane.dataset.page).toBe("form");
		expect(document.activeElement).toBe(button("All jobs"));
		await press("All jobs");
		expect(pane.dataset.page).toBe("list");
		expect(document.activeElement).toBe(button("New job"));
	});

	it("opens the form for a job to edit, and the list again when that ends", async () => {
		narrow(true);
		const pane = await show(ScheduledPane, "retro", "scheduled-pane");
		await press("Edit");
		expect(pane.dataset.page).toBe("form");
		expect(document.activeElement).toBe(button("All jobs"));
		await press("Cancel");
		expect(pane.dataset.page).toBe("list");
	});

	it("leaves the cursor alone where both columns fit", async () => {
		narrow(false);
		await show(ScheduledPane, "retro", "scheduled-pane");
		const edit = button("Edit");
		edit.focus();
		edit.click();
		await tick();
		await tick();
		expect(document.activeElement).toBe(edit);
	});

	it("keeps what was typed on the way to the list and back", async () => {
		await show(ScheduledPane, "retro", "scheduled-pane");
		await press("New job");
		scheduled.draft.instruction = "read the invoices";
		await press("All jobs");
		await press("New job");
		expect(scheduled.draft.instruction).toBe("read the invoices");
	});
});

describe("Artifacts", () => {
	it("stays as it was in Classic", async () => {
		const pane = await show(ArtifactPane, "classic", "artifacts-pane");
		expect(pane.hasAttribute("data-page")).toBe(false);
		await press("First");
		expect(document.querySelector("[data-page-turn]")).toBeNull();
	});

	it("shows the preview in the list's place, and goes back to the row it came from", async () => {
		narrow(true);
		const pane = await show(ArtifactPane, "retro", "artifacts-pane");
		expect(pane.dataset.page).toBe("list");
		await press("Second");
		expect(pane.dataset.page).toBe("preview");
		expect(document.activeElement).toBe(button("All artifacts"));
		await press("All artifacts");
		expect(pane.dataset.page).toBe("list");
		expect(artifacts.selectedId).toBeNull();
		expect(document.activeElement).toBe(button("Second"));
	});
});

describe("Android's back", () => {
	it("leaves the form for the list first, and only where one of them fits", async () => {
		narrow(true);
		const pane = await show(ScheduledPane, "retro", "scheduled-pane");
		await press("New job");
		expect(goBack([pageStep])).toBe(true);
		await tick();
		expect(pane.dataset.page).toBe("list");
		vi.restoreAllMocks();
		narrow(false);
		expect(goBack([pageStep])).toBe(false);
	});
});
