// @vitest-environment jsdom
//
// TD-5575: what the approval card says of a call it does not show whole. A long
// command has "N more lines" over the answers until its end was in view, and a
// secret that the daemon took out of the text is named. Neither holds back an
// answer.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const connection = vi.hoisted(() => ({ handlers: new Set<(event: unknown) => void>(), sent: [] as { type: string }[] }));

vi.mock("./connection-status.svelte.js", async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  onDaemonEvent: (handler: (event: unknown) => void) => {
    connection.handlers.add(handler);
    return () => connection.handlers.delete(handler);
  },
  sendToDaemon: (msg: { type: string }) => (connection.sent.push(msg), true),
}));

import ApprovalBar from "./components/ApprovalBar.svelte";
import { bindApprovals } from "./approval-store.svelte.js";
import type { ApprovalRequest } from "./protocol";

const LINE = 16;
/** Pixels of a code box, of the bar over it, where the answers begin, how far
 *  the bar is scrolled, and the lines the title takes. */
const page = { box: 4 * LINE, bar: 400, foot: 380, parts: false, up: 0, title: 0 };
/** How far the box is scrolled. */
let scrolled = 0;

const isCode = (element: Element): boolean => element.matches("pre");

beforeEach(() => {
  connection.sent.length = 0;
  Object.assign(page, { box: 4 * LINE, bar: 400, foot: 380, parts: false, up: 0, title: 0 });
  scrolled = 0;
  // The page as a browser lays it out: jsdom has no sizes of its own.
  vi.spyOn(window, "getComputedStyle").mockImplementation(
    (element) => ({ lineHeight: `${LINE}px`, paddingBottom: "0px", display: page.parts && element.matches(".actions") ? "contents" : "flex", overflowY: element.tagName === "FOOTER" && element.classList.contains("approval-bar") ? "auto" : "visible" }) as CSSStyleDeclaration,
  );
  vi.spyOn(Element.prototype, "scrollHeight", "get").mockImplementation(function (this: Element) {
    if (this.matches(".title")) return page.title * LINE;
    return isCode(this) ? (this.textContent ?? "").trimEnd().split("\n").length * LINE : 0;
  });
  vi.spyOn(Element.prototype, "clientHeight", "get").mockImplementation(function (this: Element) {
    if (this.matches(".title")) return this.scrollHeight;
    return isCode(this) ? Math.min(page.box, this.scrollHeight) : 0;
  });
  vi.spyOn(Element.prototype, "scrollTop", "get").mockImplementation(function (this: Element) {
    return isCode(this) ? scrolled : 0;
  });
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    if (this.matches(".title")) return new DOMRect(0, 28 - page.up, 300, this.clientHeight);
    if (isCode(this)) return new DOMRect(0, 100, 300, this.clientHeight);
    if (this.matches(".approval-bar")) return new DOMRect(0, 0, 300, page.bar);
    // In a low window the foot is no box of its own: its parts are.
    if (this.matches(".actions")) return page.parts ? new DOMRect(0, 0, 0, 0) : new DOMRect(0, page.foot, 300, 40);
    if (this.matches(".buttons") && page.parts) return new DOMRect(0, page.foot, 300, 40);
    return new DOMRect(0, 0, 300, 0);
  });
});

let target: HTMLElement;
let component: ReturnType<typeof mount> | null = null;

function ask(args: Record<string, unknown>, extra: Partial<ApprovalRequest> = {}): void {
  bindApprovals(null);
  bindApprovals("s1");
  target = document.body.appendChild(document.createElement("div"));
  component = mount(ApprovalBar, { target });
  const event = {
    type: "approval_request", seq: 7, session_id: "s1", tool_call_id: "tc-1", tool_name: "shell",
    arguments: args, decision_class: "B", summary: "Run it", reason: "class B", ...extra,
  };
  for (const handler of connection.handlers) handler(event);
  flushSync();
}

afterEach(() => {
  if (component !== null) void unmount(component);
  component = null;
  target.remove();
  vi.restoreAllMocks();
});

const more = (): HTMLElement | null => target.querySelector('[data-part~="approval-more"]');
const words = (): string | undefined => more()?.textContent?.trim().replace(/\s+/g, " ");
const lines = (n: number): string => Array.from({ length: n }, (_, i) => `mv ${i} there`).join("\n");

function scrollTo(line: number): void {
  scrolled = line * LINE;
  target.querySelector("pre")!.dispatchEvent(new Event("scroll"));
  flushSync();
}

describe("a long command", () => {
  it("says how many lines are still to come, until its end was in view", () => {
    ask({ command: lines(30) });
    expect(words()).toBe("26 more lines to scroll to");
    scrollTo(20);
    expect(words()).toBe("6 more lines to scroll to");
    // Back at the top, what was read was read.
    scrollTo(0);
    expect(words()).toBe("6 more lines to scroll to");
    scrollTo(25);
    expect(words()).toBe("1 more line to scroll to");
    scrollTo(26);
    // The words are gone; their place is not, or the answers would move.
    expect(more()?.dataset.state).toBe("seen");
    scrollTo(0);
    expect(more()?.dataset.state).toBe("seen");
  });

  it("never holds back an answer", () => {
    ask({ command: lines(30) });
    const button = target.querySelector<HTMLButtonElement>('[data-part~="approval-approve"]')!;
    expect(button.disabled).toBe(false);
    button.click();
    expect(connection.sent.map((msg) => msg.type)).toEqual(["approve"]);
  });

  it("counts the lines behind the answers too", () => {
    page.box = 40 * LINE;
    page.foot = 100 + 10 * LINE;
    ask({ command: lines(12) });
    expect(words()).toBe("2 more lines to scroll to");
  });

  it("counts them in a low window too, where the answers alone stand still", () => {
    page.box = 40 * LINE;
    page.foot = 100 + 10 * LINE;
    page.parts = true;
    ask({ command: lines(12) });
    expect(words()).toBe("2 more lines to scroll to");
  });

  it("counts a proposed change, and says nothing of a short command", () => {
    ask({ path: "a.md", content: lines(3) }, { diff: `--- a.md\n+++ a.md\n@@ -1 +1,9 @@\n${lines(9)}` });
    expect(words()).toBe("8 more lines to scroll to");
    void unmount(component!);
    target.remove();
    ask({ command: lines(4) });
    expect(more()).toBeNull();
  });
});

describe("a call that stands in the title alone (TD-5605)", () => {
  const mail = { to: "everyone@example.com", body: lines(45) };
  const call = { tool_name: "mcp__mail__send", summary: `Call mcp__mail__send(${JSON.stringify(mail)})` };

  it("says how many lines of it are still to come, until its end was in view", () => {
    page.title = 46;
    ask(mail, call);
    expect(words()).toBe("24 more lines to scroll to");
    page.up = 20 * LINE;
    target.querySelector(".approval-bar")!.dispatchEvent(new Event("scroll"));
    flushSync();
    expect(words()).toBe("4 more lines to scroll to");
    page.up = 30 * LINE;
    target.querySelector(".approval-bar")!.dispatchEvent(new Event("scroll"));
    flushSync();
    expect(more()?.dataset.state).toBe("seen");
  });

  it("counts them with those of the text under it", () => {
    page.title = 25;
    ask({ ...mail, query: lines(6) }, call);
    expect(words()).toBe("5 more lines to scroll to");
  });

  it("says nothing of a short one, and counts a command once", () => {
    page.title = 2;
    ask({ to: "me@example.com" }, call);
    expect(more()).toBeNull();
    void unmount(component!);
    target.remove();
    page.title = 30;
    ask({ command: lines(30) }, { summary: `Run \`${lines(30)}\`` });
    expect(words()).toBe("26 more lines to scroll to");
  });
});

describe("a secret taken out of the text", () => {
  const warned = (): string => [...target.querySelectorAll('[data-part~="approval-hidden-warn"]')].map((p) => p.textContent!.trim().replace(/\s+/g, " ")).join(" ");

  it("is named, though its value is not shown", () => {
    ask({ command: "curl -H 'Authorization: Bearer [REDACTED]' https://example.com" });
    expect(warned()).toBe("This command contains a key or password. It is shown as [REDACTED].");
  });

  it("is named in any other call too, and in no call without one", () => {
    ask({ path: ".env", content: "KEY=[REDACTED]" }, { tool_name: "fs_write" });
    expect(warned()).toBe("This call contains a key or password. It is shown as [REDACTED].");
    void unmount(component!);
    target.remove();
    ask({ command: "npm test" });
    expect(warned()).toBe("");
  });
});
