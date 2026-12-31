// @vitest-environment jsdom
//
// TD-5567: from the second line on a look may give the text of the message box
// a row of its own. The box says so in words, once the text is over one line,
// and goes on saying it until it is empty, so nothing jumps while a person
// writes. Another chat's draft starts from its own text.

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import Composer from "./components/chat/Composer.svelte";
import { DEFAULT_ATTACHMENT_LIMITS } from "./attachments";
import { session } from "./session-status.svelte.js";

const LINE = 24;
const PADDING = 10;

let target: HTMLElement;
let app: ReturnType<typeof mount>;
let measured: PropertyDescriptor | undefined;

beforeEach(() => {
  // jsdom lays nothing out: a line is what ends in a line break.
  measured = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "scrollHeight");
  Object.defineProperty(HTMLTextAreaElement.prototype, "scrollHeight", {
    configurable: true,
    get(this: HTMLTextAreaElement) {
      return this.value.split("\n").length * LINE + PADDING;
    },
  });
  session.sessionId = "one";
  target = document.createElement("div");
  document.body.appendChild(target);
  app = mount(Composer, { target, props: { limits: DEFAULT_ATTACHMENT_LIMITS, onsubmit: () => {} } });
  flushSync();
});

afterEach(() => {
  unmount(app);
  target.remove();
  session.sessionId = null;
  if (measured === undefined) Reflect.deleteProperty(HTMLTextAreaElement.prototype, "scrollHeight");
  else Object.defineProperty(HTMLTextAreaElement.prototype, "scrollHeight", measured);
});

function type(text: string): void {
  const box = target.querySelector("textarea")!;
  box.value = text;
  box.dispatchEvent(new Event("input", { bubbles: true }));
  flushSync();
}

const state = (): string | null =>
  target.querySelector('[data-part~="composer-entry"]')!.getAttribute("data-state");

describe("the message box and its second line", () => {
  it("says nothing while the text is one line", () => {
    expect(state()).toBeNull();
    type("Which invoices are still open?");
    expect(state()).toBeNull();
  });

  it("is tall from the second line until the box is empty", () => {
    type("Which invoices\nare still open?");
    expect(state()).toBe("tall");
    expect(target.querySelector("textarea")!.style.height).toBe(`${2 * LINE + PADDING}px`);
    type("Which invoices");
    expect(state()).toBe("tall");
    type("");
    expect(state()).toBeNull();
    type("Which");
    expect(state()).toBeNull();
  });

  it("does not carry it into another chat", () => {
    type("Which invoices\nare still open?");
    // The draft and the chat change together.
    session.sessionId = "two";
    type("Which");
    expect(state()).toBeNull();
  });
});
