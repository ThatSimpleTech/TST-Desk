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
import { modal } from "./modal";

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
      "1 approval is waiting",
    );
    pending.push({ sessionId: "s2", toolCallId: "tc-2" } as (typeof pending)[number]);
    flushSync();
    expect(target.textContent).toContain("2 approvals are waiting");
    dialog.remove();
    await settle();
    expect(target.textContent).not.toContain("waiting");
  });

  it("Review closes the open dialogs and goes to the card (TD-5535)", async () => {
    pending.push({ sessionId: "s1", toolCallId: "tc-1" } as (typeof pending)[number]);
    const card = document.createElement("article");
    card.tabIndex = -1;
    card.setAttribute("data-approval-card", "tc-1");
    document.body.appendChild(card);
    const closed: string[] = [];
    const open = ["Settings", "Pair a phone"].map((name) => {
      const dialog = document.createElement("div");
      dialog.setAttribute("aria-modal", "true");
      document.body.appendChild(dialog);
      const held = modal(dialog, {
        onclose: () => {
          closed.push(name);
          held.destroy();
          dialog.remove();
        },
      });
      return held;
    });
    expect(open).toHaveLength(2);
    await settle();
    (target.querySelector(".review") as HTMLButtonElement).click();
    expect(closed).toEqual(["Pair a phone", "Settings"]);
    await vi.waitFor(() => expect(document.activeElement).toBe(card));
    expect(pending).toHaveLength(1);
    card.remove();
  });

  it("keeps its room when the phone is turned", async () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true }));
    pending.push({ sessionId: "s1", toolCallId: "tc-1" } as (typeof pending)[number]);
    const dialog = document.createElement("div");
    dialog.setAttribute("aria-modal", "true");
    document.body.appendChild(dialog);
    const strip = target.querySelector(".notice") as HTMLElement;
    let height = 48;
    Object.defineProperty(strip, "offsetHeight", { get: () => height });
    await settle();
    const room = () => document.documentElement.style.getPropertyValue("--notice-clear");
    expect(room()).toBe("48px");
    height = 30;
    window.dispatchEvent(new Event("resize"));
    flushSync();
    expect(room()).toBe("30px");
    vi.unstubAllGlobals();
  });

  it("says nothing over a modal when no card waits", async () => {
    const dialog = document.createElement("div");
    dialog.setAttribute("aria-modal", "true");
    document.body.appendChild(dialog);
    await settle();
    expect(target.textContent).not.toContain("waiting for approval");
  });
});
