// @vitest-environment jsdom
//
// APPROVE-01 (audit): a card waiting behind an open modal is said above it.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

vi.mock("./connection-status.svelte.js", async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  onDaemonEvent: () => () => {},
  sendToDaemon: () => true,
}));

import ApprovalWaitingNotice from "./components/ApprovalWaitingNotice.svelte";
import { pending } from "./approval-store.svelte.js";

let target: HTMLElement;
let app: ReturnType<typeof mount>;

beforeEach(() => {
  pending.splice(0, pending.length);
  target = document.createElement("div");
  document.body.appendChild(target);
  app = mount(ApprovalWaitingNotice, { target });
  flushSync();
});

afterEach(() => {
  unmount(app);
  target.remove();
  document.querySelectorAll("[aria-modal]").forEach((el) => el.remove());
});

async function settle(): Promise<void> {
  await Promise.resolve(); // the MutationObserver's callback
  flushSync();
}

describe("the approval-waiting notice", () => {
  it("shows only while a modal covers a pending card", async () => {
    pending.push({ sessionId: "s1", toolCallId: "tc-1" } as (typeof pending)[number]);
    flushSync();
    expect(target.textContent).not.toContain("waiting for approval");
    const dialog = document.createElement("div");
    dialog.setAttribute("aria-modal", "true");
    document.body.appendChild(dialog);
    await settle();
    expect(target.querySelector('[role="status"]')?.textContent).toContain(
      "waiting for approval",
    );
    dialog.remove();
    await settle();
    expect(target.textContent).not.toContain("waiting for approval");
  });

  it("says nothing over a modal when no card waits", async () => {
    const dialog = document.createElement("div");
    dialog.setAttribute("aria-modal", "true");
    document.body.appendChild(dialog);
    await settle();
    expect(target.textContent).not.toContain("waiting for approval");
  });
});
