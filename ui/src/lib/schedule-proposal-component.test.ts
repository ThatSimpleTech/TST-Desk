// @vitest-environment jsdom
//
// TD-5263: the schedule proposal card, mounted for real. It shows the whole
// instruction, when it runs and the workspace, with Save, Edit and Dismiss.
// Every button only sends the person's decision; the card leaves when the
// daemon logs how the proposal ended, not on the click.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const connection = vi.hoisted(() => {
  const handlers = new Set<(event: unknown) => void>();
  return { handlers, sent: [] as unknown[], desktop: true };
});

vi.mock("./connection-status.svelte.js", () => ({
  onDaemonEvent: (handler: (event: unknown) => void) => {
    connection.handlers.add(handler);
    return () => connection.handlers.delete(handler);
  },
  sendToDaemon: (msg: unknown) => (connection.sent.push(msg), true),
}));

vi.mock("./open-file", async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  isTauri: () => connection.desktop,
}));

import { forgetChatAnswers } from "./card-answers";
import ScheduleProposalBar from "./components/ScheduleProposalBar.svelte";
import fixtures from "./protocol-fixtures.json";
import type { ScheduleProposal, ScheduleProposalDecision } from "./protocol";
import { bindScheduleProposal } from "./schedule-proposal-store.svelte.js";
import { saveMessage, proposalFromEvent, whenCopy } from "./schedule-proposal";
import { resetSettings, settings } from "./settings.svelte.js";

const PROPOSAL = { ...(fixtures.schedule_proposal as ScheduleProposal), session_id: "s1" };
const SAVED = {
  ...(fixtures.schedule_proposal_decision as ScheduleProposalDecision),
  session_id: "s1",
};

function emit(event: unknown): void {
  for (const handler of connection.handlers) handler(event);
  flushSync();
}

let target: HTMLElement;
let component: ReturnType<typeof mount> | null = null;

beforeEach(() => {
  connection.sent.length = 0;
  connection.desktop = true;
  resetSettings();
  forgetChatAnswers("s1");
  bindScheduleProposal(null);
  bindScheduleProposal("s1");
  target = document.createElement("div");
  document.body.appendChild(target);
  component = mount(ScheduleProposalBar, { target });
  flushSync();
});

afterEach(() => {
  if (component !== null) unmount(component);
  component = null;
  target.remove();
});

function buttons(): string[] {
  return [...target.querySelectorAll("button")].map((b) => b.textContent?.trim() ?? "");
}

function click(label: string): void {
  const button = [...target.querySelectorAll("button")].find((b) => b.textContent?.trim() === label);
  if (button === undefined) throw new Error(`no ${label} button`);
  button.click();
  flushSync();
}

describe("schedule proposal card", () => {
  it("shows the instruction whole, when, and where, and saves only on Save", () => {
    emit(PROPOSAL);
    expect(target.textContent).toContain(PROPOSAL.instruction);
    expect(target.textContent).toContain("Weekdays at 8:00 AM (Europe/London)");
    expect(target.textContent).toContain(PROPOSAL.workspace);
    expect(target.textContent).toContain("Proposed by the agent in this chat");
    expect(buttons()).toEqual(["Save", "Edit", "Dismiss"]);
    expect(connection.sent).toEqual([]);
    click("Save");
    expect(connection.sent).toEqual([
      {
        type: "save_job",
        proposal_id: PROPOSAL.proposal_id,
        proposal_session_id: "s1",
        workspace: PROPOSAL.workspace,
        instruction: PROPOSAL.instruction,
        cadence: PROPOSAL.cadence,
        next_run: null,
        timezone: PROPOSAL.timezone,
        deliver_to: "window",
      },
    ]);
    // Still there until the daemon says it was saved.
    expect(buttons()).toContain("Save");
    emit(SAVED);
    expect(buttons()).toEqual([]);
  });

  it("sends the person's edit, and Dismiss schedules nothing", () => {
    emit(PROPOSAL);
    click("Edit");
    const box = target.querySelector("textarea") as HTMLTextAreaElement;
    box.value = "Only check the lockfile.";
    box.dispatchEvent(new Event("input", { bubbles: true }));
    flushSync();
    click("Save");
    expect((connection.sent[0] as { instruction: string }).instruction).toBe(
      "Only check the lockfile.",
    );
    // Until the daemon has answered, nothing more goes out for this card.
    emit({ type: "error", seq: 1, code: "job_invalid", message: "No such time.", in_reply_to: "save_job" });
    click("Cancel");
    click("Dismiss");
    expect(connection.sent[1]).toEqual({
      type: "dismiss_schedule_proposal",
      session_id: "s1",
      proposal_id: PROPOSAL.proposal_id,
    });
  });

  it("a double click saves once; after a refusal, or a connection that came back, Save works again", () => {
    emit(PROPOSAL);
    click("Save");
    click("Save");
    click("Dismiss");
    expect(connection.sent).toHaveLength(1);
    emit({ type: "error", seq: 1, code: "job_invalid", message: "No such time.", in_reply_to: "save_job" });
    expect(target.textContent).toContain("No such time.");
    click("Save");
    expect(connection.sent).toHaveLength(2);
    // The connection broke before the daemon had it: the chat's past brings no decision.
    emit({ type: "replay_done", seq: 9, session_id: "s1", message_ids: true });
    click("Save");
    expect(connection.sent).toHaveLength(3);
    emit(SAVED);
    expect(buttons()).toEqual([]);
  });

  it("a proposal the daemon no longer holds says so and only offers Dismiss", () => {
    emit(PROPOSAL);
    click("Save");
    emit({
      type: "error",
      seq: 1,
      code: "proposal_not_found",
      message: "That proposal is no longer open. Nothing was scheduled.",
      in_reply_to: "save_job",
    });
    expect(target.textContent).toContain("Nothing was scheduled");
    expect(buttons()).toEqual(["Dismiss"]);
    click("Dismiss");
    expect(connection.sent).toHaveLength(1);
    expect(buttons()).toEqual([]);
  });

  it("ignores another session's cards and a replayed one already decided", () => {
    emit({ ...PROPOSAL, session_id: "other" });
    expect(buttons()).toEqual([]);
    emit(PROPOSAL);
    emit({ ...SAVED, decision: "expired" });
    emit(PROPOSAL);
    expect(buttons()).toEqual([]);
  });
});

describe("the tick for the switch for all chats", () => {
  const TICK = "Run without approval prompts";
  const box = () => target.querySelector<HTMLInputElement>('input[type="checkbox"]');
  const saved = () => connection.sent[0] as { allow_skip_all?: boolean };

  it("is not on the card while approvals are on", () => {
    emit(PROPOSAL);
    expect(target.textContent).not.toContain(TICK);
    expect(box()).toBeNull();
    click("Save");
    expect(saved()).not.toHaveProperty("allow_skip_all");
  });

  it("is there while they are off for all chats, empty, and nothing else is new", () => {
    emit(PROPOSAL);
    const before = target.textContent?.replaceAll(/\s+/g, " ").trim();
    settings.skipAllApprovals = true;
    flushSync();
    expect(box()!.checked).toBe(false);
    expect(box()!.disabled).toBe(false);
    expect(box()!.closest("label")!.textContent?.trim()).toBe(TICK);
    expect(target.textContent?.replaceAll(/\s+/g, " ").replace(`${TICK} `, "").trim()).toBe(before);
    click("Save");
    expect(saved().allow_skip_all).toBe(false);
  });

  it("goes with the job when the person ticks it, also over an edit", () => {
    settings.skipAllApprovals = true;
    emit(PROPOSAL);
    box()!.click();
    flushSync();
    click("Edit");
    expect(box()!.checked).toBe(true);
    click("Save");
    expect(saved().allow_skip_all).toBe(true);
  });

  it("stays as the person set it when they come back to the chat, with and without an edit", () => {
    settings.skipAllApprovals = true;
    const again = () => {
      bindScheduleProposal("s2");
      flushSync();
      bindScheduleProposal("s1");
      emit(PROPOSAL);
    };
    emit(PROPOSAL);
    box()!.click();
    flushSync();
    again();
    expect([box()!.checked, target.querySelector("textarea")]).toEqual([true, null]);
    click("Edit");
    box()!.click();
    flushSync();
    again();
    expect(target.querySelector("textarea")!.value).toBe(PROPOSAL.instruction);
    expect(box()!.checked).toBe(false);
  });

  it("is grey on a phone that may not skip approvals, and open with that permission", () => {
    connection.desktop = false;
    settings.skipAllApprovals = true;
    emit(PROPOSAL);
    expect([box()!.checked, box()!.disabled]).toEqual([false, true]);
    settings.phonePermissions = { approval_switches: { enabled: true, expires_at: null } };
    flushSync();
    expect(box()!.disabled).toBe(false);
    box()!.click();
    flushSync();
    expect(box()!.checked).toBe(true);
    // The permission can end while the card is open: then the tick does not count.
    settings.phonePermissions = {};
    flushSync();
    expect([box()!.checked, box()!.disabled]).toEqual([false, true]);
    click("Save");
    expect(saved().allow_skip_all).toBe(false);
  });

  it("is not on a card that changes a job: the job keeps its own", () => {
    settings.skipAllApprovals = true;
    const was = { instruction: "Check the mail.", cadence: "0 7 * * *", next_run: null, timezone: null };
    emit({ ...PROPOSAL, job_id: "j1", was } as ScheduleProposal);
    expect(box()).toBeNull();
    click("Save");
    expect(saved()).not.toHaveProperty("allow_skip_all");
  });
});

describe("a proposed change to a job there is", () => {
  const CHANGE = {
    ...PROPOSAL,
    job_id: "j1",
    instruction: "Check the mail and the calendar.",
    was: {
      instruction: "Check the mail.",
      cadence: "0 7 * * *",
      next_run: null,
      timezone: PROPOSAL.timezone ?? null,
    },
  } as ScheduleProposal;

  it("shows the job as it would be and as it is, and changes it only on Save", () => {
    emit(CHANGE);
    expect(target.textContent).toContain("The agent proposes a change to a scheduled job");
    expect(target.textContent).toContain("Check the mail and the calendar.");
    expect(target.textContent).toMatch(/Text until now\s*Check the mail\./);
    expect(target.textContent).toMatch(/When\s*Weekdays at 8:00 AM/);
    expect(target.textContent).toMatch(/Time until now.*7:00 AM/);
    expect(buttons()).toEqual(["Save", "Edit", "Dismiss"]);
    expect(connection.sent).toEqual([]);
    click("Save");
    // The daemon knows which job it is: a message with an id would be the pane's own save.
    expect(connection.sent[0]).toMatchObject({
      type: "save_job",
      proposal_id: PROPOSAL.proposal_id,
      instruction: "Check the mail and the calendar.",
      cadence: PROPOSAL.cadence,
    });
    expect(connection.sent[0]).not.toHaveProperty("id");
  });

  it("names nothing as changed that stays", () => {
    emit({ ...CHANGE, instruction: "Check the mail." });
    expect(target.textContent).not.toContain("Text until now");
    expect(target.textContent).toContain("Time until now");
    expect(target.textContent).not.toContain("goes back to asking");
  });

  it("says when the job stays paused, and when it no longer works without asking", () => {
    emit({ ...CHANGE, paused: true, asks_again: true });
    expect(target.textContent).toContain("The job is paused and stays paused.");
    expect(target.textContent).toContain("With this other text it goes back to asking.");
  });

  it("a pause shows the job, has Pause and no Edit, and sends the same Save", () => {
    // The daemon leaves the text empty, so that an older window shows no wrong card.
    emit({ ...CHANGE, instruction: "", stop: true, paused: true });
    expect(target.textContent).toContain("The agent proposes to pause a scheduled job");
    expect(target.textContent).toContain("Check the mail.");
    expect(target.textContent).toContain("where you can resume it");
    expect(target.textContent).not.toContain("stays paused");
    expect(buttons()).toEqual(["Pause", "Dismiss"]);
    click("Pause");
    expect(connection.sent[0]).toMatchObject({
      type: "save_job",
      proposal_id: PROPOSAL.proposal_id,
      proposal_session_id: "s1",
    });
    expect(buttons()).toContain("Pause");
    emit(SAVED);
    expect(buttons()).toEqual([]);
  });
});

describe("schedule proposal model", () => {
  it("a one-off says when, and saves its time and no cadence", () => {
    const card = proposalFromEvent({
      ...PROPOSAL,
      cadence: null,
      timezone: null,
      next_run: "2030-01-02T09:00:00Z",
      next_runs: ["2030-01-02T09:00:00Z"],
    });
    expect(card).not.toBeNull();
    expect(whenCopy(card!, "UTC")).toMatch(/^Once, /);
    const msg = saveMessage(card!);
    expect(msg.cadence).toBeNull();
    expect(msg.next_run).toBe("2030-01-02T09:00:00Z");
  });

  it("a blank instruction is not a card", () => {
    expect(proposalFromEvent({ ...PROPOSAL, instruction: "  " })).toBeNull();
  });
});
