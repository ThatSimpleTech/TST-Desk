// @vitest-environment jsdom
//
// TD-5507 (LEAD-06): before unattended work starts, the window says when no
// alert channel is on and offers to set one up. The engine names the
// channels in `setup_state`; an engine that says nothing gets no note. The
// note never holds the start back.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount, type Component } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion, JobEntry, SetupState } from "./protocol";

const connection = vi.hoisted(() => ({
	handlers: new Set<(event: unknown) => void>(),
	sent: [] as unknown[],
}));

vi.mock("./connection-status.svelte.js", () => {
	const on = (handler: (event: unknown) => void) => {
		connection.handlers.add(handler);
		return () => connection.handlers.delete(handler);
	};
	return {
		onEvent: on,
		onDaemonEvent: on,
		sendToDaemon: (msg: ClientMessageUnion) => (connection.sent.push(msg), true),
		resendToDaemon: () => true,
	};
});

vi.mock("./sessions.svelte.js", () => ({
	selectRow: () => {},
	findOrFetchSession: async () => null,
	sessions: { rows: [] },
}));

import CharterColumn from "./components/CharterColumn.svelte";
import ScheduledPane from "./components/ScheduledPane.svelte";
import ScheduleProposalBar from "./components/ScheduleProposalBar.svelte";
import { resetCharter } from "./charter.svelte.js";
import fixtures from "./protocol-fixtures.json";
import { bindScheduleProposal } from "./schedule-proposal-store.svelte.js";
import { resetScheduled, startScheduled } from "./scheduled.svelte.js";
import { closeSettings, resetSettings, settings, startSettings } from "./settings.svelte.js";

const NOTE = "No alert channel is on";
const OFFER = "Set up email and send a test message";

// Stores that subscribe on import; the others subscribe again in beforeEach.
const onImport = [...connection.handlers];

let component: ReturnType<typeof mount> | null = null;

function emit(event: unknown): void {
	for (const handler of [...connection.handlers]) handler(event as DaemonEventUnion);
	flushSync();
}

function setup(channels: string[] | undefined): void {
	const { alert_channels: _, ...state } = fixtures.setup_state as unknown as SetupState;
	emit(channels === undefined ? state : { ...state, alert_channels: channels });
}

function show(pane: Component<never>, props: Record<string, unknown> = {}): void {
	component = mount(pane as Component<Record<string, unknown>>, { target: document.body, props });
	flushSync();
}

function buttons(label: string): HTMLButtonElement[] {
	return [...document.body.querySelectorAll("button")].filter(
		(el) => el.textContent?.trim() === label,
	);
}

function notes(): Element[] {
	return [...document.body.querySelectorAll(".alert-note")];
}

function job(id: string, paused: boolean): JobEntry {
	return {
		id,
		workspace: "/ws/proj",
		instruction: "Morning brief",
		cadence: "every 1 day",
		next_run: "2026-10-02T04:00:00+00:00",
		deliver_to: "window",
		paused,
		running: false,
		last_run: null,
		last_status: null,
		last_summary: null,
		last_session_id: null,
	} as JobEntry;
}

beforeEach(() => {
	connection.handlers.clear();
	for (const handler of onImport) connection.handlers.add(handler);
	connection.sent.length = 0;
	resetSettings();
	resetScheduled();
	resetCharter();
	closeSettings();
	startSettings();
	startScheduled();
});

afterEach(async () => {
	if (component !== null) await unmount(component);
	component = null;
	document.body.replaceChildren();
	bindScheduleProposal(null);
});

function openCharter(): void {
	show(CharterColumn as Component<never>, { workspacePath: "/ws/proj" });
	buttons("Create charter")[0]?.click();
	flushSync();
}

describe("no alert channel is on", () => {
	it("says so beside a charter's Start, and Start still works", () => {
		setup([]);
		openCharter();
		expect(notes()).toHaveLength(1);
		expect(notes()[0].textContent).toContain(NOTE);
		const start = buttons("Start")[0];
		expect(start.disabled).toBe(false);
		start.click();
		flushSync();
		expect(buttons("Sign and start")).toHaveLength(1);
	});

	it("offers email set-up, where a test message can be sent", () => {
		setup([]);
		openCharter();
		buttons(OFFER)[0].click();
		flushSync();
		expect(settings.open).toBe(true);
		expect(settings.section).toBe("email");
	});

	it("says so beside Create and a paused job's Resume, not on a running job", () => {
		setup([]);
		show(ScheduledPane as Component<never>);
		expect(notes()).toHaveLength(1);
		emit({ type: "job_list", seq: 1, jobs: [job("a", true), job("b", false)] });
		expect(notes()).toHaveLength(2);
		const paused = [...document.body.querySelectorAll(".card")].map(
			(card) => card.querySelector(".alert-note") !== null,
		);
		expect(paused).toEqual([true, false]);
		expect(buttons("Create")[0].disabled).toBe(false);
		buttons("Resume")[0].click();
		expect(connection.sent.at(-1)).toMatchObject({ type: "save_job", id: "a", paused: false });
	});

	it("says so on a job the agent proposes", () => {
		setup([]);
		bindScheduleProposal("s1");
		show(ScheduleProposalBar as Component<never>);
		emit({ ...fixtures.schedule_proposal, session_id: "s1" });
		expect(notes()).toHaveLength(1);
		expect(buttons("Save")[0].disabled).toBe(false);
	});

	it("goes away once the engine names a channel", () => {
		setup([]);
		openCharter();
		expect(notes()).toHaveLength(1);
		setup(["email"]);
		expect(notes()).toHaveLength(0);
	});

	it("asks the engine again when shown and when Settings closes, and not on each answer", () => {
		const asks = () =>
			connection.sent.filter((m) => (m as ClientMessageUnion).type === "get_setup_state").length;
		setup([]);
		openCharter();
		expect(asks()).toBe(1);
		setup([]);
		expect(asks()).toBe(1);
		buttons(OFFER)[0].click();
		flushSync();
		closeSettings();
		flushSync();
		expect(asks()).toBe(2);
	});
});

describe("nothing to say", () => {
	it("stays quiet when a channel is on", () => {
		setup(["ntfy"]);
		openCharter();
		expect(notes()).toHaveLength(0);
	});

	it("stays quiet when the engine has not said", () => {
		openCharter();
		expect(notes()).toHaveLength(0);
		setup(undefined);
		expect(notes()).toHaveLength(0);
	});
});
