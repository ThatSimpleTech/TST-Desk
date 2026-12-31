// @vitest-environment jsdom
//
// Cells copied from a spreadsheet are pasted as text, and their picture is
// offered; a picture or a file with only its address beside it is attached.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount } from "svelte";
import { DEFAULT_ATTACHMENT_LIMITS } from "./attachments";
import Composer from "./components/chat/Composer.svelte";
import { pastedText } from "./paste";
import { resetSession, session } from "./session-status.svelte.js";

const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
const picture = { name: "image.png", type: "image/png" };

describe("pastedText", () => {
  it.each(["Name\tAge\nAna\t41", "42", "=SUM(A1:A9)", "See https://example.com for the rest", "a\nhttps://example.com"])(
    "takes the words %j",
    (text) => expect(pastedText(text, [picture])).toBe(text),
  );

  it.each([
    "",
    "  \n",
    "https://example.com/cat.png",
    "data:image/png;base64,iVBOR",
    "file:///home/ana/cat.png",
    "/home/ana/my cat.png",
    "C:\\Users\\ana\\cat.jpg",
    "image.png",
  ])("leaves %j to the picture", (text) => expect(pastedText(text, [picture])).toBeNull());

  it("never takes the text beside a file that is no picture", () => {
    expect(pastedText("Quarterly report", [{ name: "report.pdf", type: "application/pdf" }])).toBeNull();
  });
});

describe("a paste into the message box", () => {
  let app: ReturnType<typeof mount>;
  const show = (allowImages: boolean): void => {
    app = mount(Composer, {
      target: document.body,
      props: { limits: { ...DEFAULT_ATTACHMENT_LIMITS }, value: "", allowImages, onsubmit: () => {} },
    });
    flushSync();
  };
  const paste = (text: string): Event => {
    const event = new Event("paste", { bubbles: true, cancelable: true });
    const files = [new File([PNG], "image.png", { type: "image/png" })];
    Object.assign(event, { clipboardData: { files, getData: (type: string) => (type === "text/plain" ? text : "") } });
    document.querySelector("textarea")!.dispatchEvent(event);
    flushSync();
    return event;
  };
  const offer = () => document.querySelector<HTMLButtonElement>('[data-part~="composer-offer-attach"]');
  const chips = () => document.querySelectorAll('[aria-label="Attached files"] li').length;

  beforeEach(() => {
    resetSession();
    session.sessionId = "chat-a";
  });
  afterEach(() => {
    void unmount(app);
    document.body.replaceChildren();
    resetSession();
  });

  it("offers the picture in the chat it was pasted in, and in no other (TD-5605)", async () => {
    show(true);
    paste("Name\tAge");
    session.sessionId = "chat-b";
    flushSync();
    expect(offer()).toBeNull();
    session.sessionId = "chat-a";
    flushSync();
    offer()!.click();
    await vi.waitFor(() => {
      flushSync();
      expect(chips()).toBe(1);
    });
    session.sessionId = "chat-b";
    flushSync();
    expect([offer(), chips()]).toEqual([null, 0]);
  });

  it("pastes the cells and attaches their picture only when asked", async () => {
    show(true);
    expect(paste("Name\tAge").defaultPrevented).toBe(false);
    await tick();
    expect(chips()).toBe(0);
    offer()!.click();
    await vi.waitFor(() => {
      flushSync();
      expect(document.body.textContent).toContain("image.png");
    });
    expect(offer()).toBeNull();
  });

  it("offers no picture to a model that takes none, and still pastes the cells", () => {
    show(false);
    expect(paste("Name\tAge").defaultPrevented).toBe(false);
    expect(offer()).toBeNull();
  });

  it("attaches a picture copied from a page", async () => {
    show(true);
    expect(paste("https://example.com/cat.png").defaultPrevented).toBe(true);
    await vi.waitFor(() => {
      flushSync();
      expect(document.body.textContent).toContain("image.png");
    });
  });
});
