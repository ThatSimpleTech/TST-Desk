// Tests for OS notifications (TD-1702).
//
// The store talks to the OS only through an injected bridge, so these
// cases do not need Tauri. They pin the four acceptance criteria:
// unfocused approval, unfocused turn complete, silence when focused,
// and a single lazy permission ask.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import fixtures from "./protocol-fixtures.json";
import { describe, it, expect, beforeEach, vi } from "vitest";
import type { ClientMessageUnion, DaemonEventUnion, JobEntry } from "./protocol";

const mocks = vi.hoisted(() => ({
	handler: null as ((e: DaemonEventUnion) => void) | null,
}));

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handler = handler;
		return () => {
			mocks.handler = null;
		};
	},
	sendToDaemon: (_msg: ClientMessageUnion) => true,
}));

import { noticeActionMessage, noticeFor, runStamps, scheduledNotices, shouldNotify } from "./os-notify";
import {
	handleOsEvent,
	resetOsNotify,
	setWindowFocused,
	startOsNotify,
	type OsNotifyBridge,
} from "./os-notify.svelte.js";
import { machines } from "./machines.svelte.js";

const BUTTON_CASES = JSON.parse(
	readFileSync(resolve(process.cwd(), "../core/tests/fixtures/alert_buttons.json"), "utf-8"),
) as { name: string; summary: string; approve: boolean; deny: boolean; text?: string }[];

function approval(): DaemonEventUnion {
	return {
		type: "approval_request",
		session_id: "s1",
		seq: 2,
		tool_call_id: "tc-1",
		tool_name: "shell",
		arguments: { command: "rm -rf build/" },
		decision_class: "B",
		summary: "Run `rm -rf build/`",
		reason: "decision class B requires approval",
	} as DaemonEventUnion;
}

function turn(failed = false, errorCode: string | null = failed ? "auth_failed" : null): DaemonEventUnion {
	return {
		type: "turn_complete",
		session_id: "s1",
		seq: 3,
		tokens: 10,
		cost: 0,
		tier: "brain",
		duration: 1,
		failed,
		error_code: errorCode,
	} as DaemonEventUnion;
}

function bridge() {
	const sent: { title: string; body: string }[] = [];
	const impl: OsNotifyBridge = {
		isPermissionGranted: vi.fn(async () => false),
		requestPermission: vi.fn(async () => "granted"),
		send: vi.fn(async (n) => {
			sent.push(n);
		}),
	};
	return { impl, sent };
}

beforeEach(() => {
	resetOsNotify();
	mocks.handler = null;
});

describe("noticeFor", () => {
	it("describes an approval card", () => {
		const n = noticeFor(approval());
		expect(n?.title).toBe("Approval needed");
		expect(n?.body).toBe("Run `rm -rf build/`");
		expect(n?.kind).toBe("approval");
		expect(n?.sessionId).toBe("s1");
		expect(n?.toolCallId).toBe("tc-1");
		expect(n?.actions).toEqual([
			{ id: "approve", title: "Approve" },
			{ id: "deny", title: "Deny" },
		]);
	});

	const asks = (args: Record<string, unknown>, summary: string) =>
		noticeFor({ ...approval(), arguments: args, summary } as DaemonEventUnion)?.actions?.map((action) => action.title);

	it("offers Open, not Approve, when the banner does not show all of the call", () => {
		const long = `git commit -m "${"word ".repeat(30)}" && git push --force`;
		expect(asks({ command: long }, `Run \`${long}\``)).toEqual(["Open", "Deny"]);
		expect(asks({ command: "ls\nrm -rf ~" }, "Run `ls\nrm -rf ~`")).toEqual(["Open", "Deny"]);
		// What is written stands on the card only.
		expect(asks({ path: "src/app.py", content: "print(1)" }, "Write src/app.py")).toEqual(["Open", "Deny"]);
		expect(asks({ command: "make", cwd: "/srv/other" }, "Run `make`")).toEqual(["Open", "Deny"]);
		expect(asks({ command: "deploy --token [REDACTED]" }, "Run `deploy --token [REDACTED]`")).toEqual(["Open", "Deny"]);
		expect(asks({ command: "echo \u202Efr mr" }, "Run `echo \u202Efr mr`")).toEqual(["Open", "Deny"]);
	});

	it("offers Approve when all of it is there", () => {
		expect(asks({ command: "npm test", timeout_s: 120, background: false, cwd: null }, "Run `npm test`")).toEqual(["Approve", "Deny"]);
		expect(asks({ path: "a.md" }, "Read a.md")).toEqual(["Approve", "Deny"]);
	});

	it("offers Approve below a tool's arguments, and Open where they can't all stand there (TD-5612)", () => {
		expect(asks({ id: 7, labels: ["a", "b"] }, 'Call tag({"id":7,"labels":["a","b"]})')).toEqual(["Open", "Deny"]);
		expect(asks({ to: "x", text: "" }, 'Call note({"text":"","to":"x"})')).toEqual(["Approve", "Deny"]);
		expect(asks({}, "Call browser_screenshot({})")).toEqual(["Approve", "Deny"]);
	});

	it("shows no password that only its name gives away, in no notice (TD-5612)", () => {
		const secret = "deploy --password madeuphorse with API_KEY=madeuphorse";
		const ask = { ...approval(), type: "question_request", questions: [{ question: secret, options: [] }] };
		const plan = { ...approval(), type: "plan_review", plan: secret };
		const ended = { ...turn(), card: { state: "needs_you", line: secret, more: 0 } };
		const call = { ...approval(), arguments: { command: secret }, summary: `Run \`${secret}\`` };
		const before = runStamps([jobRow({ id: "j" })]);
		const ran = scheduledNotices(before, [jobRow({ id: "j", last_run: "2026-08-21T18:00:00+00:00", last_status: "ok", last_summary: secret })]);
		for (const notice of [...[ask, plan, ended, call].map((event) => noticeFor(event as unknown as DaemonEventUnion)), ...ran]) {
			expect(notice?.body).toContain("deploy --password [REDACTED] with API_KEY=[REDACTED]");
		}
	});

	it("offers Open for a file that is emptied, and for a text that only happens to be in the path (TD-5605)", () => {
		const write = (args: Record<string, unknown>, diff: string | null = null) =>
			noticeFor({ ...approval(), tool_name: "fs_write", arguments: { path: "src/app.py", ...args }, diff, summary: "Write src/app.py" } as DaemonEventUnion)
				?.actions?.map((action) => action.title);
		expect(write({ content: "" })).toEqual(["Open", "Deny"]);
		expect(write({ content: "a" })).toEqual(["Open", "Deny"]);
		expect(write({ content: "src" })).toEqual(["Open", "Deny"]);
		expect(write({ content: "src/app.py" })).toEqual(["Open", "Deny"]);
		expect(write({ old_string: "app", new_string: "" })).toEqual(["Open", "Deny"]);
		// A change has more to see than any line, whatever its arguments are.
		expect(write({}, "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +0,0 @@\n-all of it\n")).toEqual(["Open", "Deny"]);
		// Not even the engine's own word at the front counts.
		expect(write({ content: "Write" })).toEqual(["Open", "Deny"]);
	});

	it("takes every text of a call that stands there, a doubled one too (TD-5605)", () => {
		expect(asks({ command: "ls", cwd: "ls" }, "Run `ls`")).toEqual(["Open", "Deny"]);
		expect(asks({ command: "cp a a", cwd: "a" }, "Run `cp a a`")).toEqual(["Open", "Deny"]);
	});

	it("says that a command runs outside the closed-off space, as the card does (TD-5605)", () => {
		const line = "Runs on your computer, outside the closed-off space";
		const notice = (sandbox: object, command = "npm test") =>
			noticeFor({ ...approval(), arguments: { command }, summary: `Run \`${command}\``, sandbox } as DaemonEventUnion);
		const none = { level: "none", backend: "none", outside: true, gaps: [], line };
		expect(notice(none)?.body).toBe(`Run \`npm test\`. ${line}`);
		expect(notice(none)?.actions?.[0]?.title).toBe("Approve");
		expect(notice({ ...none, level: "full", outside: false, line: "Runs in the closed-off space" })?.body).toBe("Run `npm test`");
		// Together they have to fit, or the end of the words is not on the banner.
		expect(notice(none, "npm run build -- --mode production --out dist/site --quiet")?.actions?.[0]?.title).toBe("Open");
	});

	// The phone's alert follows the same rule in the engine (core/tstd/alerts.py),
	// and both are held to one file of cases (TD-5599).
	it.each(BUTTON_CASES)("puts the phone alert's buttons on the banner: $name", (one) => {
		const event = { ...approval(), diff: null, ...one } as unknown as DaemonEventUnion;
		const buttons = noticeFor(event)?.actions?.map((action) => action.id) ?? [];
		expect(buttons.includes("approve")).toBe(one.approve);
		expect(buttons.includes("deny")).toBe(one.deny);
		if (one.text !== undefined && one.summary.startsWith("Call ")) expect(noticeFor(event)?.body).toBe(one.text);
	});

	it("offers Open, not Approve, for a signed-in site even with a rule/hook reason or always_allow_label (W5A-2)", () => {
		const siteEvent = (over: Record<string, unknown>) =>
			noticeFor({
				...approval(),
				tool_name: "browser_navigate",
				arguments: { url: "https://github.com/settings" },
				summary: 'Call browser_navigate({"url":"https://github.com/settings"})',
				...over,
			} as DaemonEventUnion);
		for (const over of [
			{ reason: "policy rule `browser_navigate: **` → ask. The model wants to act on github.com, where you are signed in." },
			{ reason: "A hook asked for approval: check. The model wants to act on github.com, where you are signed in." },
			{ reason: "policy rule `browser_navigate: **` → ask", always_allow_label: "Always allow on github.com" },
		]) {
			const notice = siteEvent(over);
			expect(notice?.actions?.map((a) => a.title)).toEqual(["Open", "Deny"]);
			expect(notice?.body).toBe("Open github.com in the browser");
		}
	});

	it("does not put Approve on a class-C card — those open the window", () => {
		const n = noticeFor({ ...approval(), decision_class: "C" } as DaemonEventUnion);
		expect(n?.actions).toBeUndefined();
	});

	it("maps Approve/Deny onto the same verbs the card sends, saying they came from the notification", () => {
		expect(noticeActionMessage("approve", "s1", "tc-1")).toEqual({
			type: "approve",
			session_id: "s1",
			tool_call_id: "tc-1",
			via: "os_notification",
		});
		expect(noticeActionMessage("deny", "s1", "tc-1")).toMatchObject({ type: "deny", via: "os_notification" });
	});

	it("describes a finished turn", () => {
		expect(noticeFor(turn())?.title).toBe("Turn complete");
		expect(noticeFor(turn(true))?.title).toBe("Turn failed");
	});

	const ended = (more: object) => noticeFor({ ...turn(), ...more } as unknown as DaemonEventUnion);
	const NEEDS = [
		{ kind: "blocked", text: "Deploy", reason: "No login" },
		{ kind: "check", text: "npm test", reason: "2 failed\nexited with code 1" },
	];

	it("says how a job ended as its card does, and names no step and no check (TD-5607)", () => {
		const card = (state: string, line: string | null, more = 0) =>
			ended({ outcome: "needs_you", needs: NEEDS, before: NEEDS, card: { state, line, more } });
		const ask = "Which day is the open day?";
		expect(card("needs_you", ask)).toMatchObject({ title: "Needs you", body: ask });
		expect(card("needs_you", ask, 2)?.body).toBe(`${ask} 2 more things.`);
		const fails = "A test still fails, so it may not work.";
		expect(card("not_finished", fails)).toMatchObject({ title: "Not finished", body: fails });
		expect(card("waiting", "The bank's list comes on Friday.")?.title).toBe("Waiting");
		expect(card("unchecked", "CHANGELOG.md was changed after the last test.")).toMatchObject({
			title: "Done, not checked",
			body: "CHANGELOG.md was changed after the last test.",
		});
		expect(card("done", null)).toMatchObject({ title: "Done", body: "The agent finished the job" });
		expect(card("done", "One part was left out.")?.body).toBe("One part was left out.");
	});

	it("says nothing at an end that a command goes on from: the turn that it wakes does (TD-5602)", () => {
		const card = { state: "waiting", line: "The build is running.", more: 0, wakes: true };
		expect(ended({ outcome: "needs_you", needs: NEEDS, card })).toBeNull();
		const alone = { title: "Waiting", body: "The build is running." };
		expect(ended({ outcome: "needs_you", needs: NEEDS, card: { ...card, wakes: false } })).toMatchObject(alone);
	});

	it("has the title alone from an engine that makes no card", () => {
		expect(ended({ outcome: "checked" })).toMatchObject({ title: "Done", body: "The agent finished the job" });
		expect(ended({ outcome: "unchecked" })?.title).toBe("Done, not checked");
		const left = { title: "Needs you", body: "The agent finished a turn" };
		expect(ended({ outcome: "needs_you", needs: NEEDS })).toMatchObject(left);
	});

	it("says nothing of the steps from before the message", () => {
		const before = [{ kind: "open", text: "Write the footer", reason: null }];
		const plain = { title: "Turn complete", body: "The agent finished a turn" };
		expect(ended({ outcome: null, needs: [], before, card: null })).toMatchObject(plain);
		expect(ended({ outcome: null, needs: [], before })).toMatchObject(plain);
	});

	it("says once per outage that a turn waits for its model server", () => {
		const waits = (tries: number, session_id = "s1") =>
			noticeFor(
				{
					type: "provider_retry",
					session_id,
					seq: 1,
					attempt: tries + 1,
					of: tries + 1,
					code: "server_error",
					waiting: {
						failure: "The model server isn't answering (503: busy).",
						since: "2026-11-04T10:00:00Z",
						next_try: "2026-11-04T10:00:30Z",
						tries,
					},
				} as DaemonEventUnion,
				() => "Studio",
			);
		expect(waits(1)).toEqual({
			title: "Waiting for the model server",
			body: "The model server isn't answering (503: busy). The work goes on by itself when it answers.",
			kind: "turn",
		});
		expect(waits(2)).toBeNull();
		expect(waits(1, "s1:mch_0123456789ab")?.title).toBe("Waiting for the model server on Studio");
		// A short try inside one call is no wait.
		const short = { type: "provider_retry", session_id: "s1", seq: 1, attempt: 2, of: 6, code: "server_error" };
		expect(noticeFor(short as DaemonEventUnion)).toBeNull();
	});

	it("holds the card and nothing else: what never ran is on the Plan pane", () => {
		const not_run = "Not run: npm run deploy";
		expect(ended({ not_run })).toMatchObject({ title: "Turn complete", body: "The agent finished a turn" });
		expect(ended({ outcome: "checked", not_run })).toMatchObject({ title: "Done", body: "The agent finished the job" });
		const card = { state: "unchecked", line: "No test shows yet that it is right.", more: 0 };
		expect(ended({ outcome: "unchecked", card, not_run })?.body).toBe(card.line);
	});

	it("says why a turn failed in the window's words, not the raw code (TD-5233)", () => {
		expect(noticeFor(turn(true, "output_cap_thinking"))?.body).toBe("Model ran out of room to answer");
		expect(noticeFor(turn(true, "empty_completion"))?.body).toBe("No answer");
		expect(noticeFor(turn(true, "auth_failed"))?.body).toBe("API key rejected");
	});

	it("keeps a code with no written copy as the code, redacted", () => {
		expect(noticeFor(turn(true, "weird_new_code"))?.body).toBe("weird_new_code");
		expect(noticeFor(turn(true, "stopped"))?.body).toBe("stopped");
		expect(noticeFor(turn(true, null))?.body).toBe("The turn did not finish");
		const key = "sk-or-v1-" + "0".repeat(52); // tst-secret-ok
		expect(noticeFor(turn(true, `boom ${key}`))?.body).toBe("boom [REDACTED]");
	});

	it("ignores everything else", () => {
		expect(noticeFor({ type: "assistant_delta", session_id: "s1", seq: 1, delta: "x" } as DaemonEventUnion)).toBeNull();
	});

	it("redacts key-shaped strings before they reach a banner (TD-4801)", () => {
		const key = "sk-or-v1-" + "0".repeat(52); // tst-secret-ok
		const n = noticeFor({ ...approval(), summary: `Run deploy with ${key}` } as DaemonEventUnion);
		expect(n?.body).toContain("[REDACTED]");
		expect(n?.body).not.toContain(key);
	});

	it("keeps a file name that only reads like a key (TD-5161)", () => {
		const summary = "Read docs/tst-desk-gap-audit-2026-10-14.md and task-tool-availability.ts";
		expect(noticeFor({ ...approval(), summary } as DaemonEventUnion)?.body).toBe(summary);
		const glued = "x" + "sk-ant-api03-" + "aB3dE5fG7hJ9kL1mN3pQ5r"; // tst-secret-ok
		expect(noticeFor({ ...approval(), summary: glued } as DaemonEventUnion)?.body).toBe("x[REDACTED]");
	});

	it("names the computer for another computer's session (TD-5015)", () => {
		const remote = "s1:mch_0123456789ab";
		const nameOf = (mch: string) => (mch === "mch_0123456789ab" ? "TOWER" : null);
		expect(noticeFor({ ...approval(), session_id: remote } as DaemonEventUnion, nameOf)?.title).toBe(
			"Approval needed on TOWER",
		);
		expect(noticeFor({ ...turn(), session_id: remote } as DaemonEventUnion, nameOf)?.title).toBe(
			"Turn complete on TOWER",
		);
		expect(noticeFor({ ...turn(true), session_id: remote } as DaemonEventUnion, nameOf)?.title).toBe(
			"Turn failed on TOWER",
		);
		// A handle the list doesn't name yet still says it is elsewhere.
		expect(noticeFor({ ...approval(), session_id: remote } as DaemonEventUnion)?.title).toBe(
			"Approval needed on another computer",
		);
		// The notice keeps the bridged id, so Approve reaches the remote.
		expect(noticeFor({ ...approval(), session_id: remote } as DaemonEventUnion, nameOf)?.sessionId).toBe(remote);
		// This computer's own sessions are unchanged.
		expect(noticeFor(approval(), nameOf)?.title).toBe("Approval needed");
	});
});

describe("a first version (TD-5601)", () => {
	const round = (over: object) =>
		({ type: "todo_loop", session_id: "s1", seq: 3, kind: "review_started", round: 1, ...over }) as DaemonEventUnion;

	it("is one notice, with the file's name", () => {
		expect(noticeFor(round({ result: ["site/index.html", "style.css"] }))).toEqual({
			title: "A first version is ready",
			body: "index.html. It is still being checked.",
			kind: "turn",
		});
	});

	it("is none in a later round, or from an engine that names no file", () => {
		for (const over of [{ round: 2, result: [] }, {}, { kind: "sent_back" }]) expect(noticeFor(round(over))).toBeNull();
	});
});

describe("shouldNotify", () => {
	it("is silent when the window is focused", () => {
		expect(shouldNotify(true)).toBe(false);
	});

	it("fires when the window is hidden (unfocused)", () => {
		expect(shouldNotify(false)).toBe(true);
	});
});

describe("handleOsEvent", () => {
	it("does not notify or ask while focused", async () => {
		const { impl, sent } = bridge();
		startOsNotify(impl);
		setWindowFocused(true);
		await handleOsEvent(approval());
		expect(sent).toEqual([]);
		expect(impl.requestPermission).not.toHaveBeenCalled();
	});

	it("notifies an unfocused approval after a lazy permission ask", async () => {
		const { impl, sent } = bridge();
		startOsNotify(impl);
		setWindowFocused(false);
		await handleOsEvent(approval());
		expect(impl.isPermissionGranted).toHaveBeenCalledOnce();
		expect(impl.requestPermission).toHaveBeenCalledOnce();
		expect(sent[0]?.title).toBe("Approval needed");
		expect(sent[0]?.body).toBe("Run `rm -rf build/`");
		expect(sent[0]).toMatchObject({
			sessionId: "s1",
			toolCallId: "tc-1",
		});
	});

	it("titles a remote approval with the listed computer's name (TD-5015)", async () => {
		const { impl, sent } = bridge();
		impl.isPermissionGranted = vi.fn(async () => true);
		startOsNotify(impl);
		setWindowFocused(false);
		machines.list = [
			{
				id: "mch_0123456789ab",
				name: "TOWER",
				host: null,
				port: null,
				status: "connected",
				last_seen: null,
				paired_at: "2026-10-01T09:00:00Z",
				same_computer: false,
				detail: null,
			},
		];
		await handleOsEvent({ ...approval(), session_id: "s1:mch_0123456789ab" } as DaemonEventUnion);
		machines.list = [];
		expect(sent[0]?.title).toBe("Approval needed on TOWER");
	});

	it("notifies an unfocused turn completion", async () => {
		const { impl, sent } = bridge();
		impl.isPermissionGranted = vi.fn(async () => true);
		startOsNotify(impl);
		setWindowFocused(false);
		await handleOsEvent(turn());
		expect(impl.requestPermission).not.toHaveBeenCalled();
		expect(sent[0]?.title).toBe("Turn complete");
	});

	it("names the cause of an unfocused failed turn (TD-5233)", async () => {
		const { impl, sent } = bridge();
		impl.isPermissionGranted = vi.fn(async () => true);
		startOsNotify(impl);
		setWindowFocused(false);
		await handleOsEvent(turn(true, "output_cap_thinking"));
		expect(sent[0]).toMatchObject({ title: "Turn failed", body: "Model ran out of room to answer" });
	});

	it("asks permission only on the first qualifying event", async () => {
		const { impl } = bridge();
		startOsNotify(impl);
		setWindowFocused(false);
		await handleOsEvent(approval());
		await handleOsEvent(turn());
		expect(impl.requestPermission).toHaveBeenCalledOnce();
		expect(impl.send).toHaveBeenCalledTimes(2);
	});

	it("sends nothing when permission is denied", async () => {
		const { impl, sent } = bridge();
		impl.requestPermission = vi.fn(async () => "denied");
		startOsNotify(impl);
		setWindowFocused(false);
		await handleOsEvent(approval());
		expect(sent).toEqual([]);
	});
});

// A scheduled job fires when nobody is watching, so the run receipt on the
// pane is not delivery for `deliver_to: "window"` (TD-3807).
function jobRow(over: Partial<JobEntry> & Pick<JobEntry, "id">): JobEntry {
	return {
		workspace: "/ws/proj",
		instruction: "summarize the inbox",
		cadence: "every 1 hour",
		next_run: null,
		deliver_to: "window",
		paused: false,
		running: false,
		last_run: null,
		last_status: null,
		last_summary: null,
		last_session_id: null,
		...over,
	};
}

function jobList(jobs: JobEntry[], seq = 1): DaemonEventUnion {
	return { type: "job_list", seq, jobs } as DaemonEventUnion;
}

const RAN_ONCE = jobRow({
	id: "j1",
	last_run: "2026-08-21T18:00:00+00:00",
	last_status: "ok",
	last_summary: "3 new messages, none urgent",
});

function waitingJob(): JobEntry {
	return {
		...RAN_ONCE,
		last_status: "waiting",
		last_summary: "Run `echo hi`",
	};
}

describe("scheduledNotices", () => {
	it("says nothing about a job it has not seen before", () => {
		// Reconnecting must not ring for every run in the job's history.
		expect(scheduledNotices(new Map(), [RAN_ONCE])).toEqual([]);
	});

	it("announces a run that landed since the last list", () => {
		const before = runStamps([jobRow({ id: "j1" })]);
		expect(scheduledNotices(before, [RAN_ONCE])).toEqual([
			{
				title: "Scheduled job ran",
				body: "3 new messages, none urgent",
				kind: "scheduled",
			},
		]);
	});

	it.each([
		["needs_you", "Scheduled job needs you"],
		["not_finished", "Scheduled job is not finished"],
		["waiting", "Scheduled job is waiting"],
		["done", "Scheduled job ran"],
	] as const)("says how a finished job ended: %s (TD-5607)", (last_card, title) => {
		const before = runStamps([jobRow({ id: "j1" })]);
		const row: JobEntry = { ...RAN_ONCE, last_outcome: "needs_you", last_card, last_summary: "An address." };
		expect(scheduledNotices(before, [row])).toEqual([{ title, body: "An address.", kind: "scheduled" }]);
	});

	it("says that a job of an older engine needs the person (TD-5521)", () => {
		const before = runStamps([jobRow({ id: "j1" })]);
		const row: JobEntry = { ...RAN_ONCE, last_outcome: "needs_you" };
		expect(scheduledNotices(before, [row])[0].title).toBe("Scheduled job needs you");
	});

	it("says nothing when the same run is listed again", () => {
		const before = runStamps([RAN_ONCE]);
		expect(scheduledNotices(before, [RAN_ONCE])).toEqual([]);
	});

	it("marks a failure as one", () => {
		const before = runStamps([jobRow({ id: "j1" })]);
		const failed = { ...RAN_ONCE, last_status: "failed", last_summary: "workspace is gone" };
		expect(scheduledNotices(before, [failed as JobEntry])[0]).toMatchObject({
			title: "Scheduled job failed",
			body: "workspace is gone",
		});
	});

	it("holds a window notice while a retry is still armed", () => {
		const before = runStamps([jobRow({ id: "j1" })]);
		const mid = {
			...RAN_ONCE,
			last_status: "failed",
			last_summary: "attempt 1 of 2: provider down",
			attempt: 1,
		} as JobEntry;
		expect(scheduledNotices(before, [mid])).toEqual([]);
		const done = {
			...RAN_ONCE,
			last_run: "2026-08-21T18:10:00+00:00",
			last_summary: "attempt 2 of 2: digest ready",
			attempt: 0,
		} as JobEntry;
		expect(scheduledNotices(runStamps([mid]), [done])).toEqual([
			{
				title: "Scheduled job ran",
				body: "attempt 2 of 2: digest ready",
				kind: "scheduled",
			},
		]);
	});

	it("does not notify for a calendar skip", () => {
		const before = runStamps([jobRow({ id: "j1" })]);
		const skipped = {
			...RAN_ONCE,
			last_status: "skipped",
			last_summary: "calendar",
		} as JobEntry;
		expect(scheduledNotices(before, [skipped])).toEqual([]);
	});

	it("marks a skipped slot as missed, not as a run or a failure", () => {
		const before = runStamps([jobRow({ id: "j1" })]);
		const missed = {
			...RAN_ONCE,
			last_status: "missed",
			last_summary: "Skipped the 7:45 AM run — 10 h late",
		} as JobEntry;
		expect(scheduledNotices(before, [missed])[0]).toMatchObject({
			title: "Scheduled job missed",
			body: "Skipped the 7:45 AM run — 10 h late",
		});
	});

	it("announces a parked approval, then the outcome, on the same last_run", () => {
		// Settling the card does not move last_run. Status and summary do.
		expect(scheduledNotices(new Map(), [waitingJob()])).toEqual([]);
		const before = runStamps([jobRow({ id: "j1" })]);
		expect(scheduledNotices(before, [waitingJob()])).toEqual([
			{
				title: "Scheduled job is waiting for approval",
				body: "Run `echo hi`",
				kind: "scheduled",
			},
		]);
		const done = {
			...waitingJob(),
			last_status: "ok",
			last_summary: "all done",
		} as JobEntry;
		expect(scheduledNotices(runStamps([waitingJob()]), [done])).toEqual([
			{
				title: "Scheduled job ran",
				body: "all done",
				kind: "scheduled",
			},
		]);
		expect(scheduledNotices(runStamps([done]), [done])).toEqual([]);
		const mid = { ...waitingJob(), attempt: 1 } as JobEntry;
		expect(scheduledNotices(before, [mid])).toEqual([]);
	});

	it("leaves slack and ntfy alone — they already delivered themselves", () => {
		const before = runStamps([jobRow({ id: "j1", deliver_to: "slack" })]);
		const ran = { ...RAN_ONCE, deliver_to: "slack" } as JobEntry;
		expect(scheduledNotices(before, [ran])).toEqual([]);
	});

	it("falls back to the instruction when the run said nothing", () => {
		const before = runStamps([jobRow({ id: "j1" })]);
		const quiet = { ...RAN_ONCE, last_summary: null } as JobEntry;
		expect(scheduledNotices(before, [quiet])[0]?.body).toBe("summarize the inbox");
	});

	it("clamps a long summary to a glance and redacts it", () => {
		const key = "sk-or-v1-" + "0".repeat(52); // tst-secret-ok
		const before = runStamps([jobRow({ id: "j1" })]);
		const long = { ...RAN_ONCE, last_summary: `${key} ${"x".repeat(4000)}` } as JobEntry;
		const body = scheduledNotices(before, [long])[0]?.body ?? "";
		expect(body).not.toContain(key);
		expect(body).toContain("[REDACTED]");
		expect(body.length).toBeLessThanOrEqual(200);
		expect(body.endsWith("…")).toBe(true);
	});
});

describe("handleOsEvent for scheduled runs", () => {
	it("seeds silently, then announces the next run", async () => {
		const { impl, sent } = bridge();
		impl.isPermissionGranted = vi.fn(async () => true);
		startOsNotify(impl);
		setWindowFocused(false);

		await handleOsEvent(jobList([jobRow({ id: "j1" })]));
		expect(sent).toEqual([]);

		await handleOsEvent(jobList([RAN_ONCE], 2));
		expect(sent).toEqual([
			{ title: "Scheduled job ran", body: "3 new messages, none urgent" },
		]);
	});

	it("tracks runs the user watched, so the next list is not a fresh run", async () => {
		const { impl, sent } = bridge();
		impl.isPermissionGranted = vi.fn(async () => true);
		startOsNotify(impl);

		// Focused: the user saw this land on the pane.
		setWindowFocused(true);
		await handleOsEvent(jobList([jobRow({ id: "j1" })]));
		await handleOsEvent(jobList([RAN_ONCE], 2));

		// Backgrounded, and nothing new has run since.
		setWindowFocused(false);
		await handleOsEvent(jobList([RAN_ONCE], 3));
		expect(sent).toEqual([]);
	});

	it("announces every job that fired in one tick", async () => {
		const { impl, sent } = bridge();
		impl.isPermissionGranted = vi.fn(async () => true);
		startOsNotify(impl);
		setWindowFocused(false);

		await handleOsEvent(jobList([jobRow({ id: "j1" }), jobRow({ id: "j2" })]));
		await handleOsEvent(
			jobList([RAN_ONCE, { ...RAN_ONCE, id: "j2", last_summary: "build is green" }], 2),
		);
		expect(sent.map((n) => n.body)).toEqual(["3 new messages, none urgent", "build is green"]);
	});
});

describe("ask_user questions (TD-5121)", () => {
	it("a plan waiting for review rings like a question, naming its first line (TD-5123)", () => {
		const event = fixtures.plan_review as DaemonEventUnion;
		expect(noticeFor(event)).toEqual({
			title: "Plan ready for review",
			body: "Plan",
			kind: "question",
			sessionId: "sess-1",
			toolCallId: "tc-p",
		});
	});

	it("a question rings like an approval, with no buttons on the banner", () => {
		const event = {
			type: "question_request",
			session_id: "s1",
			seq: 4,
			tool_call_id: "tc-q",
			questions: [
				{ question: "Which database?", header: "", options: [], multi_select: false },
				{ question: "Which features?", header: "", options: [], multi_select: true },
			],
		} as DaemonEventUnion;
		expect(noticeFor(event)).toEqual({
			title: "Question from the agent",
			body: "Which database? (+1 more)",
			kind: "question",
			sessionId: "s1",
			toolCallId: "tc-q",
		});
	});
});
