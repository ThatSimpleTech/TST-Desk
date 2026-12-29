// @vitest-environment jsdom
//
// A new chat has a name at once and the cursor is in the message box: press
// the key, type, press Enter (TD-5527). The real stores, rail and chat pane,
// over a socket the test answers for.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount } from "svelte";
import ApprovalBar from "./components/ApprovalBar.svelte";
import ChatPane from "./components/chat/ChatPane.svelte";
import SessionRail from "./components/SessionRail.svelte";
import { chat } from "./chat-store.svelte.js";
import { connectRemote, disconnect } from "./connection-status.svelte.js";
import { closePalette, openPalette, paletteEntries, runPaletteEntry } from "./palette-store.svelte.js";
import CommandPalette from "./components/CommandPalette.svelte";
import { newSession, newSessionInWorkspace, resetSessions, selectRow, startSessions } from "./sessions.svelte.js";
import { session } from "./session-status.svelte.js";
import { clearNotifications, toasts } from "./notifications.svelte.js";
import { projects, showProjects } from "./projects.svelte.js";
import { grok, resetGrok } from "./grok.svelte.js";
import { openRecent } from "./workspaces.svelte.js";
import { resolveShortcut, type ShortcutContext } from "./shortcuts";
import { narrowMediaQuery } from "./layout-mode";
import fixtures from "./protocol-fixtures.json";
import { watchModals } from "./modal-open.svelte.js";

class FakeSocket {
  static last: FakeSocket;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  readyState = 1;
  sent: {
    type: string;
    session_id?: string;
    content?: string;
    name?: string;
    argument?: string;
    plan?: boolean;
    attachments?: { name: string }[];
  }[] = [];
  constructor() {
    FakeSocket.last = this;
  }
  send(data: string): void {
    this.sent.push(JSON.parse(data));
  }
  close(): void {
    this.onclose?.();
  }
}

const apps: ReturnType<typeof mount>[] = [];
const show = (component: typeof ApprovalBar | typeof ChatPane | typeof SessionRail | typeof CommandPalette): void => {
  apps.push(mount(component, { target: document.body }));
  flushSync();
};
const box = () => document.querySelector<HTMLTextAreaElement>(".composer textarea")!;
const filter = () => document.querySelector<HTMLInputElement>('[aria-label="Filter sessions"]')!;
const titles = () => [...document.querySelectorAll(".row-title")].map((el) => el.textContent);

function serve(...frames: unknown[]): void {
  for (const frame of frames) {
    FakeSocket.last.onmessage?.({ data: JSON.stringify(frame) });
    flushSync();
  }
}

const row = (id: string, title: string | null, minute: number) => ({
  session_id: id,
  workspace_path: "/work/app",
  state: "running",
  created_at: "2026-12-01T00:00:00Z",
  updated_at: `2026-12-01T00:0${minute}:00Z`,
  event_count: 1,
  archived: false,
  starred: false,
  title,
});
const list = (...sessions: unknown[]) => ({ type: "session_list", seq: 1, sessions });
const running = (id: string) => ({ type: "session_state", session_id: id, state: "running", seq: 1 });
const replayed = (id: string) => ({ type: "replay_done", session_id: id, seq: 1, message_ids: true });
const settled = async (): Promise<void> => {
  await tick();
  await tick();
  flushSync();
};

const type = (words: string): void => {
  box().value = words;
  box().dispatchEvent(new Event("input", { bubbles: true }));
  flushSync();
};
const enter = (): void => {
  box().dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
  flushSync();
};
const messages = () =>
  FakeSocket.last.sent
    .filter((m) => m.type === "user_message")
    .map((m) => [m.session_id, m.content, ...(m.attachments ?? []).map((a) => a.name)]);
/** Attach a file as the paperclip does. */
async function stage(name: string): Promise<void> {
  const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
  Object.defineProperty(input, "files", { value: [new File(["hello"], name, { type: "text/plain" })], configurable: true });
  input.dispatchEvent(new Event("change", { bubbles: true }));
  await vi.waitFor(() => {
    flushSync();
    expect(staged()).toContain(name);
  });
}
/** The files in the message box. */
const staged = () => document.querySelector(".composer")!.textContent!.match(/[a-z-]+\.txt/g) ?? [];
/** The engine's answer to New chat. */
const opened = async (): Promise<void> => {
  serve(running("2efd37ad-new"), list(row("2efd37ad-new", null, 2), row("aaaa1111-old", "The old chat", 1)));
  serve(replayed("2efd37ad-new"));
  await settled();
};

const HOME: ShortcutContext = { workspaceMenuOpen: false, paletteOpen: false, modalOpen: false, turnLive: false };
const press = (over: object) =>
  resolveShortcut({ key: "n", metaKey: false, ctrlKey: false, ...over }, HOME);

beforeEach(async () => {
  vi.stubGlobal("WebSocket", FakeSocket);
  // jsdom draws nothing, so it cannot scroll the palette's selected row.
  Element.prototype.scrollIntoView = () => {};
  startSessions();
  show(SessionRail);
  show(ChatPane);
  expect(connectRemote("ws://127.0.0.1:4567", "token")).toBe(true);
  await vi.waitFor(() => expect(FakeSocket.last?.onopen).toBeTruthy());
  FakeSocket.last.onopen?.();
  serve({ type: "hello_ack", version: 1, message_ids: true }, list(row("aaaa1111-old", "The old chat", 1)));
  serve(replayed("aaaa1111-old"));
});

afterEach(() => {
  for (const app of apps.splice(0)) unmount(app);
  disconnect();
  closePalette();
  resetGrok();
  chat.sessionId = null;
  chat.draft = "";
  resetSessions();
  localStorage.clear();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

describe("a new chat", () => {
  it("takes the key, what is typed and Enter, and has a name all along", async () => {
    expect(press({ ctrlKey: true })).toBe("new-session");
    document.querySelector<HTMLElement>('[aria-label="New session"]')!.focus();
    newSession();
    serve(running("2efd37ad-new"), list(row("2efd37ad-new", null, 2), row("aaaa1111-old", "The old chat", 1)));
    serve(replayed("2efd37ad-new"));
    await settled();
    expect(titles()).toEqual(["New chat", "The old chat"]);
    expect(document.activeElement).toBe(box());

    box().value = "fix the rail titles";
    box().dispatchEvent(new Event("input", { bubbles: true }));
    box().dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    flushSync();
    expect(FakeSocket.last.sent.filter((m) => m.type === "user_message")).toMatchObject([
      { session_id: "2efd37ad-new", content: "fix the rail titles" },
    ]);
    // The engine sends the name on its own as soon as it has the message.
    serve(list(row("2efd37ad-new", "fix the rail titles", 2), row("aaaa1111-old", "The old chat", 1)));
    expect(titles()).toEqual(["fix the rail titles", "The old chat"]);
  });

  it("does not type the new name for you when an unnamed chat is renamed", async () => {
    serve(list(row("2efd37ad-new", null, 2)));
    document.querySelector<HTMLButtonElement>('[aria-label="Actions for session New chat"]')!.click();
    flushSync();
    [...document.querySelectorAll<HTMLButtonElement>(".menu button")].find((b) => b.textContent?.includes("Rename"))!.click();
    flushSync();
    expect(document.querySelector<HTMLInputElement>('[aria-label="Session name"]')!.value).toBe("");
  });
});

describe("while a new chat opens", () => {
  it("takes what is typed into the new chat, and leaves the old one its own words", async () => {
    type("half a thought");
    newSession();
    await settled();
    expect(document.activeElement).toBe(box());
    expect(box().value).toBe("");
    type("words for the new chat");
    await opened();
    expect(chat.sessionId).toBe("2efd37ad-new");
    expect(box().value).toBe("words for the new chat");
    expect(messages()).toEqual([]);

    selectRow("aaaa1111-old");
    await settled();
    expect(box().value).toBe("half a thought");
  });

  it("sends what Enter sent to the new chat, in order, and keeps what came after", async () => {
    newSession();
    type("plan the trip");
    enter();
    type("by train");
    enter();
    type("and");
    expect(messages()).toEqual([]);
    await opened();
    expect(messages()).toEqual([
      ["2efd37ad-new", "plan the trip"],
      ["2efd37ad-new", "by train"],
    ]);
    expect(box().value).toBe("and");
  });

  it("gives the words back when no chat could be opened", async () => {
    type("half a thought");
    newSession();
    type("plan the trip");
    enter();
    type("by train");
    serve({ type: "error", seq: 1, session_id: "aaaa1111-old", code: "session_not_found", message: "No such chat." });
    await settled();
    expect(messages()).toEqual([]);
    expect(box().value).toBe("half a thought\n\nplan the trip\n\nby train");
  });

  it("is over at once when the engine refuses the new chat", async () => {
    newSession();
    type("plan the trip");
    serve({ type: "error", seq: 1, session_id: null, code: "unknown_preset", in_reply_to: "new_session", message: "Unknown preset." });
    await settled();
    expect(box().value).toBe("plan the trip");
    enter();
    expect(messages()).toEqual([["aaaa1111-old", "plan the trip"]]);
  });

  it("sends no file that was staged in the old chat", async () => {
    await stage("private-notes.txt");
    newSession();
    await settled();
    expect(staged()).toEqual([]);
    type("plan the trip");
    enter();
    await opened();
    expect(messages()).toEqual([["2efd37ad-new", "plan the trip"]]);
    expect(staged()).toEqual([]);
    selectRow("aaaa1111-old");
    await settled();
    expect(staged()).toEqual(["private-notes.txt"]);
  });

  it("takes a file added meanwhile into the new chat with its words", async () => {
    serve(list(row("bbbb2222-other", "Another chat", 2), row("aaaa1111-old", "The old chat", 1)));
    newSession();
    type("read this");
    await stage("sent.txt");
    enter();
    type("and this");
    await stage("waiting.txt");
    // Another chat looked at in the meantime has none of them.
    selectRow("bbbb2222-other");
    await settled();
    expect(staged()).toEqual([]);
    await opened();
    expect(messages()).toEqual([["2efd37ad-new", "read this", "sent.txt"]]);
    expect(box().value).toBe("and this");
    expect(staged()).toEqual(["waiting.txt"]);
    selectRow("aaaa1111-old");
    await settled();
    expect(staged()).toEqual([]);
  });

  it("gives the files back with the words when no chat could be opened", async () => {
    await stage("old.txt");
    newSession();
    await settled();
    type("plan the trip");
    await stage("new.txt");
    serve({ type: "error", seq: 1, session_id: "aaaa1111-old", code: "session_not_found", message: "No such chat." });
    await settled();
    expect(box().value).toBe("plan the trip");
    expect(staged()).toEqual(["old.txt", "new.txt"]);
  });

  it("leaves a chat opened in the meantime alone", async () => {
    serve(list(row("bbbb2222-other", "Another chat", 2), row("aaaa1111-old", "The old chat", 1)));
    newSession();
    type("plan the trip");
    selectRow("bbbb2222-other");
    await settled();
    expect(box().value).toBe("");
    type("for the other chat");
    await opened();
    expect(box().value).toBe("plan the trip");
    serve(list(row("2efd37ad-new", null, 3), row("bbbb2222-other", "Another chat", 2)));
    selectRow("bbbb2222-other");
    await settled();
    expect(box().value).toBe("for the other chat");
  });
});

/** A folder's own chat, as the engine answers an open_workspace. */
const folderRow = (path = "/work/other") => ({ ...row("cccc3333-folder", null, 3), workspace_path: path });
const folderOpened = async (): Promise<void> => {
  serve(running("cccc3333-folder"), list(folderRow(), row("aaaa1111-old", "The old chat", 1)));
  serve(replayed("cccc3333-folder"));
  await settled();
};

describe("while a folder opens (TD-5547)", () => {
  it("opens its chat, with what was typed and sent meanwhile", async () => {
    type("half a thought");
    openRecent("/work/other");
    await settled();
    expect(box().value).toBe("");
    type("look around");
    enter();
    type("and then");
    expect(messages()).toEqual([]);
    await folderOpened();
    expect(chat.sessionId).toBe("cccc3333-folder");
    expect(session.workspacePath).toBe("/work/other");
    expect(messages()).toEqual([["cccc3333-folder", "look around"]]);
    expect(box().value).toBe("and then");
    selectRow("aaaa1111-old");
    await settled();
    expect(box().value).toBe("half a thought");
  });

  it("does the same for a project that has no chat yet", async () => {
    expect(newSessionInWorkspace("/work/other")).toBe(true);
    type("look around");
    await folderOpened();
    expect(chat.sessionId).toBe("cccc3333-folder");
    expect(box().value).toBe("look around");
  });

  it("gives the words back when the folder cannot be opened", async () => {
    type("half a thought");
    openRecent("/work/gone");
    type("look around");
    // Another folder's failure is not the answer.
    serve({ type: "error", seq: 1, code: "workspace_not_found", in_reply_to: "list_commands", message: "No such folder." });
    await settled();
    expect(box().value).toBe("look around");
    serve({ type: "error", seq: 1, code: "workspace_not_found", in_reply_to: "open_workspace", message: "No such folder." });
    await settled();
    expect(chat.sessionId).toBe("aaaa1111-old");
    expect(box().value).toBe("half a thought\n\nlook around");
  });

  /** The chat of another folder, which only the list shows. */
  const passedBy = () => serve(running("bbbb2222-wrong"), list(row("bbbb2222-wrong", null, 2), row("aaaa1111-old", "The old chat", 1)));

  it("goes to the folder picked last, with everything that was written (TD-5605)", async () => {
    type("half a thought");
    openRecent("/work/wrong");
    await settled();
    await stage("notes.txt");
    type("sent too early");
    enter();
    type("and more");
    openRecent("/work/other");
    await settled();
    // Nothing went anywhere, and all of it is there to see.
    expect(box().value).toBe("sent too early\n\nand more");
    expect(staged()).toEqual(["notes.txt"]);
    enter();
    passedBy();
    await settled();
    expect(chat.sessionId).toBe("aaaa1111-old");
    expect(messages()).toEqual([]);
    type("and then");
    await folderOpened();
    expect(chat.sessionId).toBe("cccc3333-folder");
    expect(session.workspacePath).toBe("/work/other");
    expect(messages()).toEqual([["cccc3333-folder", "sent too early\n\nand more", "notes.txt"]]);
    expect(box().value).toBe("and then");
    selectRow("aaaa1111-old");
    await settled();
    expect(box().value).toBe("half a thought");
  });

  it("goes there too when New chat was pressed first, or the first folder is gone (TD-5605)", async () => {
    newSession();
    openRecent("/work/other");
    type("look around");
    passedBy();
    // That chat goes on: it is not the answer to the second ask either.
    serve({ ...running("bbbb2222-wrong"), state: "idle", seq: 2 });
    await folderOpened();
    expect([chat.sessionId, box().value]).toEqual(["cccc3333-folder", "look around"]);

    openRecent("/work/gone");
    openRecent("/work/fourth");
    type("still here");
    serve({ type: "error", seq: 1, code: "workspace_not_found", in_reply_to: "open_workspace", message: "No such folder." });
    await settled();
    expect(box().value).toBe("still here");
    serve(running("dddd4444-fourth"));
    await settled();
    expect([chat.sessionId, box().value]).toEqual(["dddd4444-fourth", "still here"]);
  });

  it("opens the first of two chats when the same folder is pressed twice", async () => {
    openRecent("/work/other");
    openRecent("/work/other");
    type("look around");
    await folderOpened();
    expect([chat.sessionId, box().value]).toEqual(["cccc3333-folder", "look around"]);
    // The second one is no answer to what is asked next.
    openRecent("/work/fourth");
    serve(running("bbbb2222-twice"), running("dddd4444-fourth"));
    await settled();
    expect(chat.sessionId).toBe("dddd4444-fourth");
  });

  it("New chat says that one is coming with the folder, and shows its box (TD-5605)", async () => {
    openRecent("/work/other");
    showProjects();
    flushSync();
    expect(newSession()).toBe(false);
    await settled();
    expect(projects.surface).toBe("home");
    expect(document.activeElement).toBe(box());
    expect(toasts.map((toast) => toast.title)).toEqual(["The folder is still opening"]);
    // It is one press on New chat, so there is one new chat.
    expect(FakeSocket.last.sent.filter((m) => m.type === "new_session")).toEqual([]);
    clearNotifications();
    // Pressed twice for itself there is nothing to say: its box is there.
    await folderOpened();
    expect([newSession(), newSession()]).toEqual([true, false]);
    expect(toasts).toHaveLength(0);
  });

  it("leaves the cursor in an open dialog, such as the first steps", async () => {
    const dialog = document.createElement("div");
    dialog.setAttribute("aria-modal", "true");
    const button = document.createElement("button");
    dialog.append(button);
    document.body.append(dialog);
    const stop = watchModals();
    button.focus();
    openRecent("/work/other");
    await folderOpened();
    expect(chat.sessionId).toBe("cccc3333-folder");
    expect(document.activeElement).toBe(button);
    stop();
  });
});

describe("a command given before the chat's engine is known", () => {
  const PLAN = "/plan build a shed";
  const grokState = (id: string) => ({ ...running(id), engine: "grok" });
  const plans = () => FakeSocket.last.sent.filter((m) => m.type === "set_plan").map((m) => [m.session_id, m.plan]);

  it("reaches a new Grok chat whole (TD-5553)", async () => {
    newSession();
    type(PLAN);
    enter();
    serve(grokState("2efd37ad-new"));
    await settled();
    expect(messages()).toEqual([["2efd37ad-new", PLAN]]);
    expect(plans()).toEqual([]);
  });

  it("still switches plan mode on in a new chat of the built-in engine", async () => {
    newSession();
    type(PLAN);
    enter();
    serve({ ...running("2efd37ad-new"), engine: "native" });
    await settled();
    expect(plans()).toHaveLength(1);
    expect(messages()).toEqual([["2efd37ad-new", "build a shed"]]);
  });

  it("waits in the box of a chat picked from the list until its engine is known", async () => {
    serve(list(row("bbbb2222-grok", "On Grok", 2), row("aaaa1111-old", "The old chat", 1)));
    selectRow("bbbb2222-grok");
    await settled();
    type(PLAN);
    enter();
    expect(messages()).toEqual([]);
    expect(box().value).toBe(PLAN);
    serve(grokState("bbbb2222-grok"), replayed("bbbb2222-grok"));
    await settled();
    expect(messages()).toEqual([["bbbb2222-grok", PLAN]]);
    expect(plans()).toEqual([]);
    expect(box().value).toBe("");
  });

  it("stays unsent in the chat it was typed in when that chat is left", async () => {
    serve(list(row("bbbb2222-grok", "On Grok", 2), row("aaaa1111-old", "The old chat", 1)));
    selectRow("bbbb2222-grok");
    await settled();
    type(PLAN);
    enter();
    selectRow("aaaa1111-old");
    await settled();
    expect(box().value).toBe("");
    selectRow("bbbb2222-grok");
    await settled();
    serve(grokState("bbbb2222-grok"), replayed("bbbb2222-grok"));
    await settled();
    expect(box().value).toBe(PLAN);
    expect(messages()).toEqual([]);
  });

  describe("picked from Grok's list", () => {
    const pick = (): void => {
      type("/rev");
      document.querySelector<HTMLButtonElement>('[aria-label="Grok commands"] button')!.click();
      flushSync();
    };
    const ran = () => FakeSocket.last.sent.filter((m) => m.type === "run_grok_command").map((m) => [m.session_id, m.name]);

    beforeEach(() => {
      grok.commands = [{ name: "review", description: "Look at the change" }];
      newSession();
      pick();
    });

    it("runs in the new chat", async () => {
      expect(ran()).toEqual([]);
      serve(grokState("2efd37ad-new"));
      await settled();
      expect(ran()).toEqual([["2efd37ad-new", "review"]]);
      expect(box().value).toBe("");
    });

    it("is in the box when the new chat has no such command", async () => {
      serve({ ...running("2efd37ad-new"), engine: "native" });
      await settled();
      expect(ran()).toEqual([]);
      expect(messages()).toEqual([]);
      expect(box().value.trim()).toBe("/review");
    });
  });
});

describe("a suggestion (TD-5554)", () => {
  beforeEach(async () => {
    serve(running("aaaa1111-old"), replayed("aaaa1111-old"));
    await settled();
  });

  const press = (words: string): void => {
    [...document.querySelectorAll<HTMLButtonElement>('[aria-label="Suggestions"] button')]
      .find((b) => b.textContent?.trim() === words)!
      .click();
    flushSync();
  };

  it("pressed while a chat opens is that chat's, and the one before keeps its words", async () => {
    type("half a thought");
    newSession();
    await settled();
    press("Review this repo");
    expect(box().value).toBe("Review this repo");
    await opened();
    expect(box().value).toBe("Review this repo");
    selectRow("aaaa1111-old");
    await settled();
    expect(box().value).toBe("half a thought");
  });

  it("goes behind words that are there, and takes the place of another suggestion", () => {
    press("Review this repo");
    press("Explain this codebase");
    expect(box().value).toBe("Explain this codebase");
    type("In Spanish please.");
    press("Review this repo");
    expect(box().value).toBe("In Spanish please.\n\nReview this repo");
  });
});

describe("the cursor", () => {
  it("goes to the message box when a chat is opened, from the palette too", async () => {
    serve(list(row("bbbb2222-two", "Two", 2), row("aaaa1111-old", "The old chat", 1)));
    selectRow("bbbb2222-two");
    await settled();
    expect(document.activeElement).toBe(box());
    // The open one too: its row keeps nothing to type into.
    filter().focus();
    selectRow("bbbb2222-two");
    await settled();
    expect(document.activeElement).toBe(box());

    filter().focus();
    show(CommandPalette);
    openPalette();
    await settled();
    expect(document.activeElement).not.toBe(box());
    runPaletteEntry(paletteEntries().find((e) => e.title === "Attach to The old chat")!);
    await settled();
    expect(chat.sessionId).toBe("aaaa1111-old");
    expect(document.activeElement).toBe(box());
  });

  it("stays where it is on a phone, where it would raise the keyboard", async () => {
    vi.stubGlobal("matchMedia", (media: string) => ({ matches: media === narrowMediaQuery(), media }));
    box().blur();
    serve(list(row("bbbb2222-two", "Two", 2), row("aaaa1111-old", "The old chat", 1)));
    selectRow("bbbb2222-two");
    await settled();
    expect(document.activeElement).not.toBe(box());
  });

  it("is in the box of the chat the window opens with", async () => {
    await settled();
    expect(chat.sessionId).toBe("aaaa1111-old");
    expect(document.activeElement).toBe(box());
  });

  it("is not taken from a field in use when the window opens a chat by itself", async () => {
    filter().focus();
    // The open chat was deleted elsewhere: the window falls back to the next one.
    serve(list(row("bbbb2222-two", "Two", 2)));
    await settled();
    expect(chat.sessionId).toBe("bbbb2222-two");
    expect(document.activeElement).toBe(filter());
  });
});

describe("the key", () => {
  it("is Cmd+N or Ctrl+N, once per press", () => {
    expect(press({ metaKey: true })).toBe("new-session");
    expect(press({ ctrlKey: true, key: "N" })).toBe("new-session");
    expect(press({ ctrlKey: true, repeat: true })).toBeNull();
    expect(press({})).toBeNull();
    expect(press({ ctrlKey: true, shiftKey: true })).toBeNull();
    expect(press({ ctrlKey: true, altKey: true })).toBeNull();
  });

  it("does nothing behind an open dialog", () => {
    expect(
      resolveShortcut({ key: "n", metaKey: true, ctrlKey: false }, { ...HOME, modalOpen: true }),
    ).toBeNull();
  });
});

describe("a key that takes the cursor to the message box (TD-5605)", () => {
  const DRAFT = "please do not yet del";
  /** Enter where the focus is, as a browser gives it: on a button it is a click too. */
  const enterHere = async (more: KeyboardEventInit = {}): Promise<void> => {
    const at = document.activeElement as HTMLElement;
    const event = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true, ...more });
    // jsdom counts an event's time from another moment than the page's clock.
    Object.defineProperty(event, "timeStamp", { value: performance.now() });
    if (at.dispatchEvent(event) && at instanceof HTMLButtonElement) at.click();
    await settled();
  };

  beforeEach(() => type(DRAFT));

  it("does not send the words there when it is held down or pressed twice on Approve", async () => {
    show(ApprovalBar);
    serve(running("aaaa1111-old"), replayed("aaaa1111-old"), { ...fixtures.approval_request, session_id: "aaaa1111-old", tool_call_id: "tc-9", decision_class: "B", seq: 2 });
    document.querySelector<HTMLElement>('[data-part~="approval-approve"]')!.focus();
    await enterHere();
    expect(FakeSocket.last.sent.map((m) => m.type)).toContain("approve");
    expect(document.activeElement).toBe(box());
    await enterHere();
    await enterHere({ repeat: true });
    expect(messages()).toEqual([]);
    expect(box().value).toBe(DRAFT);
    // Who goes on writing sends as ever.
    type(`${DRAFT}ete it`);
    await enterHere();
    expect(messages()).toEqual([["aaaa1111-old", `${DRAFT}ete it`]]);
  });

  it("nor on a chat in the list, whose words those are", async () => {
    serve(list(row("bbbb2222-other", "Another chat", 2), row("aaaa1111-old", "The old chat", 1)));
    selectRow("bbbb2222-other");
    await settled();
    const line = [...document.querySelectorAll<HTMLElement>("button")].find((b) => b.textContent?.includes("The old chat"))!;
    line.focus();
    await enterHere();
    expect(box().value).toBe(DRAFT);
    expect(document.activeElement).toBe(box());
    await enterHere();
    await enterHere({ repeat: true });
    expect(messages()).toEqual([]);
    expect(box().value).toBe(DRAFT);
  });
});
