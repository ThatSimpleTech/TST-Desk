// @vitest-environment jsdom
//
// INTERACT-02 + APPROVE-01: the approval card, mounted for real behind the
// real bar. Two gated calls in a row; the second card mounts where the first
// was. The tail of the first answer (a double-click's second click, a second
// Enter, a held Enter) must not approve the second, and a card that appears
// while the person is typing must not take the keyboard.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const connection = vi.hoisted(() => {
  const handlers = new Set<(event: unknown) => void>();
  return { handlers, sent: [] as Array<Record<string, unknown>> };
});

vi.mock("./connection-status.svelte.js", async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  onDaemonEvent: (handler: (event: unknown) => void) => {
    connection.handlers.add(handler);
    return () => connection.handlers.delete(handler);
  },
  sendToDaemon: (msg: Record<string, unknown>) => {
    connection.sent.push(msg);
    return true;
  },
}));

import ApprovalBar from "./components/ApprovalBar.svelte";
import ApprovalCard from "./components/ApprovalCard.svelte";
import { approvalFromEvent } from "./approval";
import { ARM_MS, REARM_MS, cardKey, clickDecides, disarm, newArming, notePress } from "./approval-arming";
import { bindApprovals, pending } from "./approval-store.svelte.js";
import type { ApprovalRequest } from "./protocol";

function request(id: string, command: string): ApprovalRequest {
  return {
    type: "approval_request",
    session_id: "s1",
    tool_call_id: id,
    tool_name: "shell",
    arguments: { command },
    decision_class: "B",
    summary: `Run \`${command}\``,
    reason: "decision class B requires approval",
    seq: 1,
  };
}

function emit(event: unknown): void {
  for (const handler of connection.handlers) handler(event);
  flushSync();
}

let target: HTMLElement;
let app: ReturnType<typeof mount>;

beforeEach(() => {
  vi.useFakeTimers();
  bindApprovals(null);
  pending.splice(0, pending.length);
  connection.sent.length = 0;
  bindApprovals("s1");
  target = document.createElement("div");
  document.body.appendChild(target);
  app = mount(ApprovalBar, { target });
});

afterEach(() => {
  unmount(app);
  target.remove();
  vi.useRealTimers();
});

const decisions = () => connection.sent.filter((m) => m.type === "approve" || m.type === "deny");
const approveButton = () => target.querySelector<HTMLButtonElement>(".btn--approve")!;
const card = () => target.querySelector<HTMLElement>("[data-approval-card]")!;

/** Each on a spot of its own, as two buttons on a page are: a second press on the
 *  same spot at once is a double press (several-cards.test.ts). */
let spot = 0;

function realClick(button: HTMLElement, detail = 1): void {
  spot += 100;
  button.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
  button.dispatchEvent(new MouseEvent("click", { bubbles: true, detail, clientY: spot }));
  flushSync();
}

function key(el: HTMLElement, init: KeyboardEventInit): void {
  el.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init }));
  flushSync();
}

function arm(): void {
  vi.advanceTimersByTime(ARM_MS);
  flushSync();
}

describe("a new card", () => {
  it("does not take focus from the composer", () => {
    const composer = document.createElement("textarea");
    document.body.appendChild(composer);
    composer.focus();
    emit(request("tc-1", "echo focus-steal-test"));
    arm();
    expect(document.activeElement).toBe(composer);
    expect(target.querySelector('[role="status"]')?.textContent).toContain("Approval needed");
    composer.remove();
  });

  it("is immediately responsive on mount without an artificial delay", () => {
    emit(request("tc-1", "rm -rf build"));
    expect(ARM_MS).toBe(0);
    expect(approveButton().getAttribute("aria-disabled")).toBe("false");
    realClick(approveButton());
    expect(decisions()).toHaveLength(1);
  });

  it("plain Enter never approves; Ctrl+Enter does immediately", () => {
    emit(request("tc-1", "rm -rf build"));
    key(card(), { key: "Enter" });
    expect(decisions()).toEqual([]);
    key(card(), { key: "Enter", ctrlKey: true });
    expect(decisions().map((m) => m.tool_call_id)).toEqual(["tc-1"]);
  });
});

describe("rapid clicks and keyboard repeats", () => {
  async function answerFirst(): Promise<void> {
    emit(request("tc-1", "rm -rf build"));
    emit(request("tc-2", "git push --force"));
  }

  it("a held Ctrl+Enter auto-repeat is swallowed", async () => {
    await answerFirst();
    key(card(), { key: "Enter", ctrlKey: true });
    // Auto-repeat while the key is held.
    key(card(), { key: "Enter", ctrlKey: true, repeat: true });
    key(card(), { key: "Enter", ctrlKey: true, repeat: true });
    expect(decisions()).toHaveLength(1);
  });

  it("Esc denies the card immediately", () => {
    emit(request("tc-1", "rm -rf build"));
    key(card(), { key: "Escape" });
    expect(decisions().map((m) => m.type)).toEqual(["deny"]);
  });
});

describe("the rules", () => {
  it("starts armed immediately and accepts clicks without a dead-click window", () => {
    const fresh = newArming();
    expect(fresh.armed).toBe(true);
    expect(clickDecides(fresh, 0)).toBe(true);
    expect(clickDecides(fresh, 1)).toBe(true);
    expect(clickDecides(notePress(fresh), 1)).toBe(true);
  });

  it("chords", () => {
    const armed = newArming();
    const base = { repeat: false, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false };
    expect(cardKey(armed, { ...base, key: "Enter" })).toBeNull();
    expect(cardKey(armed, { ...base, key: "Enter", metaKey: true })).toBe("approve");
    expect(cardKey(armed, { ...base, key: "Enter", ctrlKey: true, shiftKey: true })).toBeNull();
    expect(cardKey(armed, { ...base, key: "a", repeat: true })).toBe("swallow");
    expect(cardKey(armed, { ...base, key: "Escape" })).toBe("deny");
  });
});

describe("two stacked cards", () => {
  it("each card approves immediately on click without dropping clicks when rows shift", () => {
    emit(request("tc-1", "echo first"));
    emit(request("tc-2", "echo second"));
    const button = (id: string) =>
      target.querySelector<HTMLButtonElement>(`[data-approval-card="${id}"] .btn--approve`)!;
    realClick(button("tc-1"));
    expect(decisions().map((m) => m.tool_call_id)).toEqual(["tc-1"]);
    realClick(button("tc-2"));
    expect(decisions().map((m) => m.tool_call_id)).toEqual(["tc-1", "tc-2"]);
  });

  it("scrolling the bar does not disarm a card", () => {
    emit(request("tc-1", "echo scroll"));
    const el = target.querySelector<HTMLElement>("[data-approval-card]")!;
    el.getBoundingClientRect = () => ({ left: 0, top: 300 }) as DOMRect;
    el.getBoundingClientRect = () => ({ left: 0, top: 80 }) as DOMRect; // scrolled
    realClick(approveButton());
    expect(decisions().map((m) => m.tool_call_id)).toEqual(["tc-1"]);
  });
});

describe("in-place approval_request update on same toolCallId (W3C-1)", () => {
  function writeRequest(diff: string, overrides: Partial<ApprovalRequest> = {}): ApprovalRequest {
    return {
      type: "approval_request",
      session_id: "s1",
      tool_call_id: "tc-1",
      tool_name: "fs_write",
      arguments: { path: "app.py" },
      decision_class: "B",
      summary: "Write app.py",
      reason: "decision class B requires approval",
      proposed_always_allow: { tool: "fs_write", args: "app.py", effect: "auto" },
      diff,
      seq: 1,
      ...overrides,
    };
  }

  afterEach(() => {
    localStorage.clear();
  });

  it("re-arms for 500ms and clears Always allow + note when diff changes on same toolCallId", () => {
    emit(writeRequest("--- a/app.py\n+++ b/app.py\n-old = 1\n+new = 1"));
    const alwaysBox = target.querySelector<HTMLInputElement>('input[type="checkbox"]')!;
    const noteInput = target.querySelector<HTMLInputElement>('[data-part~="approval-note"]')!;

    alwaysBox.checked = true;
    alwaysBox.dispatchEvent(new Event("change", { bubbles: true }));
    noteInput.value = "old diff ok";
    noteInput.dispatchEvent(new Event("input", { bubbles: true }));
    flushSync();
    expect(approveButton().textContent).toContain("Always allow");

    // Engine restarts and file changed on disk -> same toolCallId with new diff.
    emit(writeRequest("--- a/app.py\n+++ b/app.py\n-user_edit = 999\n+wiped_out = 0", { seq: 2 }));

    const newApprove = target.querySelector<HTMLButtonElement>('[data-part~="approval-approve"]')!;
    const newDeny = target.querySelector<HTMLButtonElement>('[data-part~="approval-deny"]')!;
    const newBox = target.querySelector<HTMLInputElement>('input[type="checkbox"]')!;
    const newNote = target.querySelector<HTMLInputElement>('[data-part~="approval-note"]')!;

    expect(target.querySelector('[data-part~="approval-code"]')?.textContent).toContain("wiped_out");
    expect(newApprove.getAttribute("aria-disabled")).toBe("true");
    expect(newDeny.getAttribute("aria-disabled")).toBe("true");
    expect(newBox.checked).toBe(false);
    expect(newNote.value).toBe("");
    expect(newApprove.textContent).toContain("Approve");
    expect(newApprove.textContent).not.toContain("Always allow");

    // 0ms click, keyboard shortcuts, and 499ms click are all rejected.
    realClick(newApprove);
    realClick(newDeny);
    key(card(), { key: "Enter", ctrlKey: true });
    key(card(), { key: "Escape" });
    vi.advanceTimersByTime(REARM_MS - 1);
    flushSync();
    realClick(newApprove);
    expect(connection.sent).toEqual([]);

    // At 500ms it re-arms and approves once (NOT always_allow, no old note).
    vi.advanceTimersByTime(1);
    flushSync();
    expect(newApprove.getAttribute("aria-disabled")).toBe("false");
    realClick(newApprove);
    expect(connection.sent).toEqual([{ type: "approve", session_id: "s1", tool_call_id: "tc-1" }]);
  });

  it("keeps state and stays armed on an identical duplicate approval_request", () => {
    const req = writeRequest("--- a/app.py\n+++ b/app.py\n-old = 1\n+new = 1");
    emit(req);
    const alwaysBox = target.querySelector<HTMLInputElement>('input[type="checkbox"]')!;
    const noteInput = target.querySelector<HTMLInputElement>('[data-part~="approval-note"]')!;
    alwaysBox.checked = true;
    alwaysBox.dispatchEvent(new Event("change", { bubbles: true }));
    noteInput.value = "still applies";
    noteInput.dispatchEvent(new Event("input", { bubbles: true }));
    flushSync();

    emit({ ...req, seq: 2 });
    expect(approveButton().getAttribute("aria-disabled")).toBe("false");
    expect(target.querySelector<HTMLInputElement>('input[type="checkbox"]')!.checked).toBe(true);
    expect(target.querySelector<HTMLInputElement>('[data-part~="approval-note"]')!.value).toBe("still applies");
    realClick(approveButton());
    expect(connection.sent).toEqual([{ type: "always_allow", session_id: "s1", tool_call_id: "tc-1" }]);
  });

  it("disarms for 500ms when no_pending_approval resurfaces a changed request", () => {
    emit(writeRequest("-old\n+new"));
    realClick(approveButton());
    expect(connection.sent).toHaveLength(1);
    connection.sent.length = 0;

    emit(writeRequest("-user\n+changed", { seq: 2 }));
    emit({ type: "error", code: "no_pending_approval", message: "", session_id: "s1", tool_call_id: "tc-1" });

    expect(approveButton().getAttribute("aria-disabled")).toBe("true");
    realClick(approveButton());
    expect(connection.sent).toEqual([]);
    vi.advanceTimersByTime(REARM_MS);
    flushSync();
    expect(approveButton().getAttribute("aria-disabled")).toBe("false");
    realClick(approveButton());
    expect(connection.sent).toEqual([{ type: "approve", session_id: "s1", tool_call_id: "tc-1" }]);
  });

  it("disarm() blocks notePress, clickDecides, and keyboard chords", () => {
    const off = disarm();
    expect(off.armed).toBe(false);
    expect(notePress(off).armed).toBe(false);
    expect(clickDecides(off, 1)).toBe(false);
    expect(clickDecides(off, 0)).toBe(false);
    expect(cardKey(off, { key: "Enter", repeat: false, ctrlKey: true, metaKey: false, altKey: false, shiftKey: false })).toBe("swallow");
    expect(cardKey(off, { key: "Escape", repeat: false, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false })).toBe("swallow");
  });

  it("standalone ApprovalCard resets state and rejects pre-swap pointerdown when prop changes", () => {
    const host = document.createElement("div");
    document.body.appendChild(host);
    pending.splice(0, pending.length, approvalFromEvent(writeRequest("-a\n+b")));
    const props = {
      get approval() {
        return pending[0]!;
      },
    };
    const standalone = mount(ApprovalCard, { target: host, props });
    flushSync();
    try {
      const btn = host.querySelector<HTMLButtonElement>('[data-part~="approval-approve"]')!;
      const box = host.querySelector<HTMLInputElement>('input[type="checkbox"]')!;
      const note = host.querySelector<HTMLInputElement>('[data-part~="approval-note"]')!;
      box.checked = true;
      box.dispatchEvent(new Event("change", { bubbles: true }));
      note.value = "old";
      note.dispatchEvent(new Event("input", { bubbles: true }));
      flushSync();

      // Finger goes down on old diff, then prop swaps to new diff in place.
      btn.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
      pending[0] = approvalFromEvent(writeRequest("-c\n+d"));
      flushSync();

      expect(btn.getAttribute("aria-disabled")).toBe("true");
      expect(box.checked).toBe(false);
      expect(note.value).toBe("");

      // Even after 500ms, releasing that pre-swap press does not decide.
      vi.advanceTimersByTime(REARM_MS + 100);
      flushSync();
      btn.dispatchEvent(new MouseEvent("click", { bubbles: true, detail: 1 }));
      flushSync();
      expect(connection.sent).toEqual([]);
    } finally {
      unmount(standalone);
      host.remove();
    }
  });
});
