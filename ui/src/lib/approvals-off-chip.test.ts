// @vitest-environment jsdom
//
// The badge "Approvals are off" (TD-5326) went on 2026-12-28, at the owner's
// request (DECISIONS.md, TD-5567): nothing in the window's head or foot says
// it, in any look, on a phone or a computer. Where the state is told is
// Settings > Policy, and there one click turns approvals on again.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount, type Component } from "svelte";
import type { ClientMessageUnion } from "./protocol";

const mocks = vi.hoisted(() => ({ sent: [] as ClientMessageUnion[] }));

vi.mock("./connection-status.svelte.js", async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  startConnection: () => () => {},
  onEvent: () => () => undefined,
  sendToDaemon: (msg: ClientMessageUnion) => (mocks.sent.push(msg), true),
  ws: { state: "connected" },
}));
vi.mock("@tauri-apps/api/event", () => ({ listen: async () => () => {}, emit: async () => {} }));

import AppShell from "./components/AppShell.svelte";
import PolicyRuleList from "./components/PolicyRuleList.svelte";
import { narrowMediaQuery } from "./layout-mode";
import { LOOKS } from "./looks/looks";
import { FACTS_BARS } from "./looks/facts-bars.test-util";
import { setLook } from "./looks/store.svelte.js";
import { settings } from "./settings.svelte.js";

let app: ReturnType<typeof mount> | null = null;

beforeEach(() => {
  Element.prototype.scrollIntoView ??= () => {};
  vi.stubGlobal("ResizeObserver", class {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  });
  mocks.sent = [];
});

afterEach(() => {
  if (app !== null) void unmount(app);
  app = null;
  document.body.replaceChildren();
  settings.skipAllApprovals = false;
  settings.open = false;
  vi.unstubAllGlobals();
});

function put(component: unknown, props: Record<string, unknown> = {}): HTMLElement {
  const target = document.createElement("div");
  document.body.appendChild(target);
  app = mount(component as Component<Record<string, unknown>>, { target, props });
  flushSync();
  return target;
}

/** Everything an element says: its words, and what a reader or a tooltip adds. */
function says(element: Element): string {
  const named = [element, ...element.querySelectorAll("*")].flatMap((el) =>
    ["title", "aria-label", "aria-description"].map((name) => el.getAttribute(name) ?? ""),
  );
  return [element.textContent ?? "", ...named].join(" ");
}

describe("while approvals are off", () => {
  describe.each(LOOKS.map((look) => look.id))("%s", (look) => {
    it.each([["a computer", false], ["a phone", true]] as const)("the head and the foot of the window say nothing of it on %s", (_where, phone) => {
      vi.stubGlobal("matchMedia", (media: string) => ({
        media,
        matches: phone && media === narrowMediaQuery(),
        addEventListener: () => {},
        removeEventListener: () => {},
      }));
      setLook(look);
      settings.skipAllApprovals = true;
      const target = put(AppShell);
      const bars = [...target.querySelectorAll('[data-part~="header"], [data-part~="foot"], [data-part~="facts"]')];
      expect(bars.length).toBeGreaterThan(1);
      for (const bar of bars) expect(says(bar)).not.toMatch(/approval|without asking/i);
    });
  });

  it.each(FACTS_BARS)("%s is the same as while they are on", (_where, look, Bar) => {
    setLook(look);
    const on = put(Bar, { pickDirectory: async () => null }).innerHTML;
    settings.skipAllApprovals = true;
    flushSync();
    expect(document.body.firstElementChild!.innerHTML).toBe(on);
  });

  // A phone the computer does not let turn approvals off can still turn them on.
  it.each(LOOKS.flatMap((look) => [[look.id, "a computer", true], [look.id, "a phone", false]] as const))("Settings > Policy says it in %s on %s, and one click turns approvals on again", (look, _where, canSkipAll) => {
    setLook(look);
    settings.skipAllApprovals = true;
    const target = put(PolicyRuleList, { sessionId: "s1", canSkipAll });
    const title = [...target.querySelectorAll("p")].find((p) => p.textContent === "Dangerously skip permissions")!;
    const skip = target.querySelector<HTMLButtonElement>(`button[role="switch"][aria-labelledby="${title.id}"]`)!;
    expect(skip.getAttribute("aria-checked")).toBe("true");
    expect(skip.textContent).toBe("On");
    expect(skip.disabled).toBe(false);
    skip.click();
    flushSync();
    expect(target.querySelector('[role="alertdialog"]')).toBeNull();
    expect(mocks.sent).toEqual([{ type: "set_skip_all_approvals", enabled: false }]);
  });
});
