// @vitest-environment jsdom
//
// TD-5423: a delegate, workflow task or checker child's tool calls are
// relayed onto the parent's log with worker_id and parent_call_id. Activity
// draws them under their delegate or workflow row, shut by default, the row
// saying how many calls it holds; the chat and the Files pane leave them out.

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import TimelineEntryRow from "./components/TimelineEntryRow.svelte";
import { Timeline, type TimelineEntry } from "./timeline";
import { foldTimeline, workerLabel } from "./timeline-view";
import { foldFileWrites } from "./files";
import type { DaemonEventUnion } from "./protocol";

const SID = "s1";
let seq = 0;

function call(id: string, name: string, worker?: { w: string; parent: string }): DaemonEventUnion {
  return {
    type: "tool_call",
    seq: ++seq,
    session_id: SID,
    tool_call_id: id,
    name,
    arguments: {},
    decision_class: "A",
    ...(worker ? { worker_id: worker.w, parent_call_id: worker.parent } : {}),
  } as DaemonEventUnion;
}

function result(id: string, worker?: { w: string; parent: string }, diff?: string): DaemonEventUnion {
  return {
    type: "tool_result",
    seq: ++seq,
    session_id: SID,
    tool_call_id: id,
    status: "success",
    output: "ok",
    truncated: false,
    ...(diff ? { diff } : {}),
    ...(worker ? { worker_id: worker.w, parent_call_id: worker.parent } : {}),
  } as DaemonEventUnion;
}

/** The daemon's link (round 3): logged while the call that starts the run is dispatched. */
function started(worker: { w: string; parent: string }): DaemonEventUnion {
  return {
    type: "worker_run_started",
    seq: ++seq,
    session_id: SID,
    worker_id: worker.w,
    parent_call_id: worker.parent,
  } as DaemonEventUnion;
}

function card(id: string, worker: { w: string; parent: string }): DaemonEventUnion {
  return {
    type: "approval_request",
    seq: ++seq,
    session_id: SID,
    tool_call_id: id,
    tool_name: "shell",
    arguments: {},
    decision_class: "B",
    summary: "make",
    reason: "asks",
    worker_id: worker.w,
    parent_call_id: worker.parent,
  } as DaemonEventUnion;
}

function stopped(id: string, worker: { w: string; parent: string }, code: string): DaemonEventUnion {
  return {
    type: "tool_result",
    seq: ++seq,
    session_id: SID,
    tool_call_id: id,
    status: "error",
    error_code: code,
    output: "Not finished",
    truncated: false,
    worker_id: worker.w,
    parent_call_id: worker.parent,
  } as DaemonEventUnion;
}

const W1 = { w: "run-a", parent: "call_d" };
const W2 = { w: "run-b", parent: "call_wf" };

/** A turn with a delegate (two child calls), a workflow (one task, one
 *  checker call) and a plain call of the session's own. */
function session(): TimelineEntry[] {
  seq = 0;
  const timeline = new Timeline();
  timeline.bind(SID);
  timeline.pushAll([
    { type: "user_turn", seq: ++seq, session_id: SID, turn_id: "t1", content: "go" } as DaemonEventUnion,
    call("call_d", "delegate"),
    started(W1),
    call("call_d/c0", "fs_read", W1),
    result("call_d/c0", W1),
    call("call_d/c1", "fs_list", W1),
    result("call_d/c1", W1),
    result("call_d"),
    call("call_wf", "workflow"),
    started(W2),
    call("call_wf.1/c0", "fs_read", W2),
    result("call_wf.1/c0", W2),
    started({ w: "run-c", parent: "call_wf" }),
    call("call_wf.1.check/c0", "fs_grep", { w: "run-c", parent: "call_wf" }),
    result("call_wf.1.check/c0", { w: "run-c", parent: "call_wf" }),
    result("call_wf"),
    call("call_own", "fs_read"),
    result("call_own"),
  ]);
  return [...timeline.entries];
}

const titles = (rows: TimelineEntry[]) => rows.map((r) => `${r.kind}:${r.title}`);

describe("worker rows in Activity (TD-5423)", () => {
  it("keeps the ids on the entries", () => {
    const child = session().find((e) => e.toolCallId === "call_d/c0" && e.kind === "tool_call");
    expect(child?.workerId).toBe("run-a");
    expect(child?.parentCallId).toBe("call_d");
  });

  it("hides a child's rows under its delegate or workflow row by default, with a count", () => {
    const view = foldTimeline(session(), "all", new Set());
    expect(titles(view.rows)).toEqual([
      "turn:Turn 1",
      "tool_call:delegate",
      "tool_result:Result",
      "tool_call:workflow",
      "tool_result:Result",
      "tool_call:fs_read",
      "tool_result:Result",
    ]);
    const [delegate, workflow] = view.rows.filter((r) => r.kind === "tool_call");
    expect(view.workers.get(delegate.id)).toEqual({ calls: 2, rows: 4, open: false });
    expect(view.workers.get(workflow.id)).toEqual({ calls: 2, rows: 4, open: false });
    expect(workerLabel(view.workers.get(delegate.id)!)).toBe("2 worker calls");
    expect(view.nested.size).toBe(0);
    // The turn still counts them as its rows.
    expect(view.turns.get("turn:1")?.matched).toBe(14);
  });

  it("draws them right under that row, nested, once it is opened", () => {
    const entries = session();
    const delegate = entries.find((e) => e.title === "delegate")!;
    const view = foldTimeline(entries, "all", new Set(), new Set([delegate.id]));
    expect(titles(view.rows).slice(0, 7)).toEqual([
      "turn:Turn 1",
      "tool_call:delegate",
      "tool_call:fs_read",
      "tool_result:Result",
      "tool_call:fs_list",
      "tool_result:Result",
      "tool_result:Result",
    ]);
    expect(view.rows.slice(2, 6).every((r) => view.nested.has(r.id))).toBe(true);
    expect(view.nested.has(view.rows[6].id)).toBe(false);
    expect(view.workers.get(delegate.id)?.open).toBe(true);
  });

  it("hides them with the turn when the turn is folded", () => {
    const entries = session();
    const delegate = entries.find((e) => e.title === "delegate")!;
    const view = foldTimeline(entries, "all", new Set(["turn:1"]), new Set([delegate.id]));
    expect(titles(view.rows)).toEqual(["turn:Turn 1"]);
    expect(view.turns.get("turn:1")).toEqual({ matched: 14, hidden: 14 });
  });

  it("draws a child whose delegate row is not in the window as an ordinary row", () => {
    const entries = session().filter((e) => e.title !== "delegate");
    const view = foldTimeline(entries, "all", new Set());
    expect(view.rows.filter((r) => r.parentCallId === "call_d")).toHaveLength(4);
  });

  it("never nests a background worker's rows under a later fs_read with the same id", () => {
    seq = 0;
    const timeline = new Timeline();
    timeline.bind(SID);
    const bg = { w: "run-bg", parent: "call_0" };
    timeline.pushAll([
      { type: "user_turn", seq: ++seq, session_id: SID, turn_id: "t1", content: "go" } as DaemonEventUnion,
      call("call_0", "delegate"),
      started(bg),
      result("call_0"),
      { type: "user_turn", seq: ++seq, session_id: SID, turn_id: "t2", content: "more" } as DaemonEventUnion,
      call("call_0", "fs_read"),
      result("call_0"),
      call("run-bg/c0", "fs_list", bg),
      result("run-bg/c0", bg),
    ]);
    const entries = [...timeline.entries];
    const delegate = entries.find((e) => e.title === "delegate")!;
    const read = entries.find((e) => e.title === "fs_read")!;
    const view = foldTimeline(entries, "all", new Set(), new Set([delegate.id, read.id]));
    expect(view.workers.get(read.id)).toBeUndefined();
    expect(view.workers.get(delegate.id)).toEqual({ calls: 1, rows: 2, open: true });
    // Drawn under the delegate row in turn 1, nested, not after the fs_read.
    expect(titles(view.rows)).toEqual([
      "turn:Turn 1",
      "tool_call:delegate",
      "tool_call:fs_list",
      "tool_result:Result",
      "tool_result:Result",
      "turn:Turn 2",
      "tool_call:fs_read",
      "tool_result:Result",
    ]);
  });

  it("keeps a whole run under the delegate it began under, though a later one shares the id", () => {
    // Review round 2: a server that numbers every reply's calls from call_0.
    // Background delegate A starts run A; the next reply's delegate B is
    // call_0 too; run A's later rows stay under A, never split off to B.
    seq = 0;
    const timeline = new Timeline();
    timeline.bind(SID);
    const a = { w: "run-a", parent: "call_0" };
    const b = { w: "run-b", parent: "call_0" };
    timeline.pushAll([
      { type: "user_turn", seq: ++seq, session_id: SID, turn_id: "t1", content: "go" } as DaemonEventUnion,
      call("call_0", "delegate"),
      started(a),
      result("call_0"),
      call("run-a/c0", "fs_read", a),
      result("run-a/c0", a),
      call("call_0", "delegate"),
      started(b),
      result("call_0"),
      call("run-b/c0", "fs_grep", b),
      result("run-b/c0", b),
      call("run-a/c1", "fs_list", a),
      result("run-a/c1", a),
    ]);
    const entries = [...timeline.entries];
    const [first, second] = entries.filter((e) => e.title === "delegate");
    const view = foldTimeline(entries, "all", new Set(), new Set([first.id, second.id]));
    expect(view.workers.get(first.id)).toEqual({ calls: 2, rows: 4, open: true });
    expect(view.workers.get(second.id)).toEqual({ calls: 1, rows: 2, open: true });
    expect(titles(view.rows)).toEqual([
      "turn:Turn 1",
      "tool_call:delegate",
      "tool_call:fs_read",
      "tool_result:Result",
      "tool_call:fs_list",
      "tool_result:Result",
      "tool_result:Result",
      "tool_call:delegate",
      "tool_call:fs_grep",
      "tool_result:Result",
      "tool_result:Result",
    ]);
  });

  it("never moves a run under a delegate that came after its first row", () => {
    // The window opened mid-run: its delegate is not in the list, and a
    // later delegate with the same id does not take it.
    seq = 0;
    const timeline = new Timeline();
    timeline.bind(SID);
    const a = { w: "run-a", parent: "call_0" };
    timeline.pushAll([
      call("run-a/c0", "fs_read", a),
      result("run-a/c0", a),
      call("call_0", "delegate"),
      result("call_0"),
      call("run-a/c1", "fs_list", a),
      result("run-a/c1", a),
    ]);
    const entries = [...timeline.entries];
    const delegate = entries.find((e) => e.title === "delegate")!;
    const view = foldTimeline(entries, "all", new Set(), new Set([delegate.id]));
    expect(view.workers.size).toBe(0);
    expect(view.nested.size).toBe(0);
  });

  it("draws a run the daemon never linked on its own, though a call shares the id", () => {
    seq = 0;
    const timeline = new Timeline();
    timeline.bind(SID);
    const bg = { w: "run-bg", parent: "call_0" };
    timeline.pushAll([
      call("call_0", "fs_read"),
      result("call_0"),
      call("run-bg/c0", "fs_list", bg),
      result("run-bg/c0", bg),
    ]);
    const view = foldTimeline([...timeline.entries], "all", new Set());
    expect(view.workers.size).toBe(0);
    expect(view.nested.size).toBe(0);
    expect(titles(view.rows)).toEqual([
      "tool_call:fs_read",
      "tool_result:Result",
      "tool_call:fs_list",
      "tool_result:Result",
    ]);
  });

  it("calls a card cancelled only when its worker was stopped while it was open", () => {
    seq = 0;
    const timeline = new Timeline();
    timeline.bind(SID);
    const w = { w: "run-x", parent: "call_d" };
    timeline.pushAll([
      call("run-x/c0", "shell", w),
      card("run-x/c0", w),
      stopped("run-x/c0", w, "approval_stopped"),
    ]);
    const entry = timeline.entries.find((e) => e.kind === "approval")!;
    expect(entry.details.status).toBe("cancelled");
  });

  it("keeps a card approved when its worker was stopped after the person approved it", () => {
    // Review round 3: the call ran, then its run was stopped mid-call; the
    // audit says approved, and so does Activity.
    seq = 0;
    const timeline = new Timeline();
    timeline.bind(SID);
    const w = { w: "run-x", parent: "call_d" };
    timeline.pushAll([
      call("run-x/c0", "shell", w),
      card("run-x/c0", w),
      stopped("run-x/c0", w, "cancelled"),
    ]);
    const entry = timeline.entries.find((e) => e.kind === "approval")!;
    expect(entry.details.status).toBe("approved");
  });

  it("nests two background runs both from call_0 each under its own delegate", () => {
    // Review round 3: both delegates end before either run's first row.
    seq = 0;
    const timeline = new Timeline();
    timeline.bind(SID);
    const a = { w: "run-a", parent: "call_0" };
    const b = { w: "run-b", parent: "call_0" };
    timeline.pushAll([
      { type: "user_turn", seq: ++seq, session_id: SID, turn_id: "t1", content: "go" } as DaemonEventUnion,
      call("call_0", "delegate"),
      started(a),
      result("call_0"),
      call("call_0", "delegate"),
      started(b),
      result("call_0"),
      call("run-a/c0", "fs_read", a),
      call("run-b/c0", "fs_grep", b),
      result("run-a/c0", a),
      result("run-b/c0", b),
    ]);
    const entries = [...timeline.entries];
    const [first, second] = entries.filter((e) => e.title === "delegate");
    const view = foldTimeline(entries, "all", new Set(), new Set([first.id, second.id]));
    expect(titles(view.rows)).toEqual([
      "turn:Turn 1",
      "tool_call:delegate",
      "tool_call:fs_read",
      "tool_result:Result",
      "tool_result:Result",
      "tool_call:delegate",
      "tool_call:fs_grep",
      "tool_result:Result",
      "tool_result:Result",
    ]);
    expect(view.workers.get(first.id)).toEqual({ calls: 1, rows: 2, open: true });
    expect(view.workers.get(second.id)).toEqual({ calls: 1, rows: 2, open: true });
  });

  it("leaves both runs alone when two delegates in one reply share an id, as the audit does", () => {
    // Review round 4: both calls are waiting when each run starts, so the
    // daemon's link cannot say which; the audit names the run on neither
    // row, and Activity put both under the second.
    seq = 0;
    const timeline = new Timeline();
    timeline.bind(SID);
    const a = { w: "run-a", parent: "call_0" };
    const b = { w: "run-b", parent: "call_0" };
    timeline.pushAll([
      { type: "user_turn", seq: ++seq, session_id: SID, turn_id: "t1", content: "go" } as DaemonEventUnion,
      call("call_0", "delegate"),
      call("call_0", "delegate"),
      started(a),
      call("run-a/c0", "fs_read", a),
      result("run-a/c0", a),
      result("call_0"),
      started(b),
      call("run-b/c0", "fs_grep", b),
      result("run-b/c0", b),
      result("call_0"),
    ]);
    const entries = [...timeline.entries];
    const delegates = entries.filter((e) => e.title === "delegate").map((e) => e.id);
    const view = foldTimeline(entries, "all", new Set(), new Set(delegates));
    expect(view.workers.size).toBe(0);
    expect(view.nested.size).toBe(0);
    expect(entries.filter((e) => e.runParent !== undefined)).toEqual([]);
  });

  it("nests a run under a call_0 of this turn, though last turn's call_0 got no result", () => {
    // A turn that ended (here, cut) leaves its call waiting on nothing; the
    // audit writer does not count it, and nor does Activity.
    seq = 0;
    const timeline = new Timeline();
    timeline.bind(SID);
    const a = { w: "run-a", parent: "call_0" };
    timeline.pushAll([
      { type: "user_turn", seq: ++seq, session_id: SID, turn_id: "t1", content: "go" } as DaemonEventUnion,
      call("call_0", "shell"),
      { type: "session_state", seq: ++seq, session_id: SID, state: "cancelled" } as DaemonEventUnion,
      { type: "user_turn", seq: ++seq, session_id: SID, turn_id: "t2", content: "again" } as DaemonEventUnion,
      call("call_0", "delegate"),
      started(a),
      call("run-a/c0", "fs_read", a),
      result("run-a/c0", a),
      result("call_0"),
    ]);
    const entries = [...timeline.entries];
    const delegate = entries.find((e) => e.title === "delegate")!;
    const view = foldTimeline(entries, "all", new Set(), new Set([delegate.id]));
    expect(view.workers.get(delegate.id)).toEqual({ calls: 1, rows: 2, open: true });
  });

  it("puts a worker's card with its run, not under a later call with the same id", () => {
    seq = 0;
    const timeline = new Timeline();
    timeline.bind(SID);
    const a = { w: "run-a", parent: "call_0" };
    const b = { w: "run-b", parent: "call_0" };
    timeline.pushAll([
      call("call_0", "delegate"),
      started(a),
      result("call_0"),
      call("call_0", "delegate"),
      started(b),
      result("call_0"),
      call("run-a/c0", "shell", a),
      card("run-a/c0", a),
    ]);
    const entries = [...timeline.entries];
    const [first, second] = entries.filter((e) => e.title === "delegate");
    const view = foldTimeline(entries, "all", new Set(), new Set([first.id, second.id]));
    expect(view.workers.get(first.id)).toEqual({ calls: 1, rows: 2, open: true });
    expect(view.workers.get(second.id)).toBeUndefined();
    expect(titles(view.rows).slice(0, 3)).toEqual(["tool_call:delegate", "tool_call:shell", "approval:make"]);
  });

  it("nests a worker's own delegate's run under that worker's call", () => {
    seq = 0;
    const timeline = new Timeline();
    timeline.bind(SID);
    const outer = { w: "run-a", parent: "call_0" };
    const inner = { w: "run-n", parent: "run-a/call_0" };
    timeline.pushAll([
      call("call_0", "delegate"),
      started(outer),
      call("run-a/call_0", "delegate", outer),
      started(inner),
      call("run-n/call_0", "fs_read", inner),
      result("run-n/call_0", inner),
      result("run-a/call_0", outer),
      result("call_0"),
    ]);
    const entries = [...timeline.entries];
    const top = entries.find((e) => e.title === "delegate" && e.workerId === undefined)!;
    const own = entries.find((e) => e.title === "delegate" && e.workerId === "run-a")!;
    const read = entries.find((e) => e.title === "fs_read")!;
    expect(read.runParent).toBe(own.id);
    const shut = foldTimeline(entries, "all", new Set(), new Set([top.id]));
    expect(shut.workers.get(top.id)).toEqual({ calls: 1, rows: 2, open: true });
    expect(shut.workers.get(own.id)).toEqual({ calls: 1, rows: 2, open: false });
    const open = foldTimeline(entries, "all", new Set(), new Set([top.id, own.id]));
    expect(titles(open.rows)).toEqual([
      "tool_call:delegate",
      "tool_call:delegate",
      "tool_call:fs_read",
      "tool_result:Result",
      "tool_result:Result",
      "tool_result:Result",
    ]);
    expect(open.rows.slice(1, 5).every((r) => open.nested.has(r.id))).toBe(true);
  });

  it("leaves a child's write out of the Files pane", () => {
    seq = 0;
    const timeline = new Timeline();
    timeline.bind(SID);
    const diff = "--- a/x.md\n+++ b/x.md\n@@ -0,0 +1 @@\n+x\n";
    timeline.pushAll([call("call_d/w", "fs_write", W1), result("call_d/w", W1, diff)]);
    expect(foldFileWrites(timeline.entries).writeCount).toBe(0);
  });
});

describe("TimelineEntryRow's worker toggle (TD-5423)", () => {
  let target: HTMLElement;
  let component: ReturnType<typeof mount> | null = null;

  beforeEach(() => {
    target = document.createElement("div");
    document.body.appendChild(target);
  });

  afterEach(() => {
    if (component !== null) unmount(component);
    component = null;
    target.remove();
  });

  it("says how many calls it holds and asks to open them", () => {
    const delegate = session().find((e) => e.title === "delegate")!;
    let toggled = 0;
    component = mount(TimelineEntryRow, {
      target,
      props: {
        entry: delegate,
        expanded: false,
        ontoggle: () => {},
        workers: { calls: 2, rows: 4, open: false },
        onworkers: () => (toggled += 1),
      },
    });
    flushSync();
    const toggle = target.querySelector<HTMLButtonElement>(".workers");
    expect(toggle?.textContent?.trim()).toBe("2 worker calls");
    expect(toggle?.getAttribute("aria-expanded")).toBe("false");
    toggle?.click();
    expect(toggled).toBe(1);
  });

  it("draws a nested row indented and without a toggle of its own", () => {
    const child = session().find((e) => e.toolCallId === "call_d/c0")!;
    component = mount(TimelineEntryRow, {
      target,
      props: { entry: child, expanded: false, ontoggle: () => {}, nested: true },
    });
    flushSync();
    expect(target.querySelector(".row")?.classList.contains("row--nested")).toBe(true);
    expect(target.querySelector(".workers")).toBeNull();
  });
});
