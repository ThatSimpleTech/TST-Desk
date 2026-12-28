// @vitest-environment jsdom
//
// What takes a moment to arrive stays with the chat it was meant for
// (TD-5552): a file still being read, a photo, dictated words. The real
// stores and chat pane, over a socket the test answers for.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount } from "svelte";
import ChatPane from "./components/chat/ChatPane.svelte";
import { chat } from "./chat-store.svelte.js";
import { connectRemote, disconnect } from "./connection-status.svelte.js";
import { dictation, resetDictation } from "./dictation.svelte.js";
import { newSession, resetSessions, selectRow, startSessions } from "./sessions.svelte.js";
import { settings } from "./settings.svelte.js";

class FakeSocket {
  static last: FakeSocket;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  readyState = 1;
  sent: { type: string }[] = [];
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

class FakeRecorder {
  static isTypeSupported = (): boolean => true;
  state = "inactive";
  mimeType = "audio/webm";
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  start(): void {
    this.state = "recording";
  }
  stop(): void {
    this.state = "inactive";
    this.ondataavailable?.({ data: new Blob([new Uint8Array([1, 2, 3])]) });
    this.onstop?.();
  }
}

const OLD = "aaaa1111-old";
const OTHER = "bbbb2222-other";
const NEW = "2efd37ad-new";
let app: ReturnType<typeof mount>;
const box = () => document.querySelector<HTMLTextAreaElement>(".composer textarea")!;
const staged = () => document.querySelector(".composer")!.textContent!.match(/[a-z-]+\.txt/g) ?? [];
const sent = (type: string) => FakeSocket.last.sent.filter((m) => m.type === type);

function serve(...frames: unknown[]): void {
  for (const frame of frames) FakeSocket.last.onmessage?.({ data: JSON.stringify(frame) });
  flushSync();
}
const settled = async (): Promise<void> => {
  for (let i = 0; i < 6; i++) await tick();
  flushSync();
};
const row = (id: string, minute: number) => ({
  session_id: id,
  workspace_path: "/work/app",
  state: "running",
  created_at: "2026-12-01T00:00:00Z",
  updated_at: `2026-12-01T00:0${minute}:00Z`,
  event_count: 1,
  archived: false,
  starred: false,
  title: id,
});
const list = (...sessions: unknown[]) => ({ type: "session_list", seq: 1, sessions });
const go = async (id: string): Promise<void> => {
  selectRow(id);
  await settled();
};
const open = async (): Promise<void> => {
  serve({ type: "session_state", session_id: NEW, state: "running", seq: 1 }, list(row(NEW, 3), row(OTHER, 1), row(OLD, 2)));
  await settled();
};

/** Pick a file whose bytes are not there yet. The answer hands them over. */
function pickSlow(name: string, bytes = new TextEncoder().encode("hello")): () => Promise<void> {
  let bytesAreThere = (_: ArrayBuffer): void => {};
  const file = new File([bytes], name);
  file.arrayBuffer = () => new Promise((resolve) => (bytesAreThere = resolve));
  const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
  Object.defineProperty(input, "files", { value: [file], configurable: true });
  input.dispatchEvent(new Event("change", { bubbles: true }));
  return async () => {
    bytesAreThere(bytes.buffer as ArrayBuffer);
    await settled();
  };
}

beforeEach(async () => {
  vi.stubGlobal("WebSocket", FakeSocket);
  startSessions();
  app = mount(ChatPane, { target: document.body });
  flushSync();
  expect(connectRemote("ws://127.0.0.1:4567", "token")).toBe(true);
  await vi.waitFor(() => expect(FakeSocket.last?.onopen).toBeTruthy());
  FakeSocket.last.onopen?.();
  serve({ type: "hello_ack", version: 1, message_ids: true }, list(row(OLD, 2), row(OTHER, 1)));
  await settled();
  expect(chat.sessionId).toBe(OLD);
});

afterEach(() => {
  void unmount(app);
  disconnect();
  chat.sessionId = null;
  chat.draft = "";
  resetSessions();
  resetDictation();
  settings.speechEnabled = settings.speechReady = false;
  localStorage.clear();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

describe("a file still being read", () => {
  it("goes to the chat it was picked in, not to the one in view", async () => {
    const arrives = pickSlow("private-notes.txt");
    await go(OTHER);
    await arrives();
    expect(staged()).toEqual([]);
    await go(OLD);
    expect(staged()).toEqual(["private-notes.txt"]);
  });

  it("stays out of a chat that was opened meanwhile", async () => {
    const arrives = pickSlow("private-notes.txt");
    newSession();
    await settled();
    await open();
    await arrives();
    expect(chat.sessionId).toBe(NEW);
    expect(staged()).toEqual([]);
    await go(OLD);
    expect(staged()).toEqual(["private-notes.txt"]);
  });

  it("follows the box of a chat that opens into that chat", async () => {
    newSession();
    await settled();
    const arrives = pickSlow("for-the-new-one.txt");
    await open();
    await arrives();
    expect(chat.sessionId).toBe(NEW);
    expect(staged()).toEqual(["for-the-new-one.txt"]);
    await go(OLD);
    expect(staged()).toEqual([]);
  });

  it("keeps the reason it was refused with the chat it was picked in", async () => {
    const arrives = pickSlow("tool.bin", new Uint8Array([0, 1, 2]));
    await go(OTHER);
    await arrives();
    expect(document.querySelector('[data-part~="composer-refusal"]')).toBeNull();
    await go(OLD);
    expect(document.querySelector('[data-part~="composer-refusal"]')!.textContent).toContain("tool.bin");
  });
});

describe("dictated words", () => {
  const mic = () => document.querySelector<HTMLButtonElement>('[data-part~="dictation-button"]')!;
  const key = async (type: "keydown" | "keyup", which: string, repeat = false): Promise<KeyboardEvent> => {
    const event = new KeyboardEvent(type, { key: which, repeat, bubbles: true, cancelable: true });
    mic().dispatchEvent(event);
    await settled();
    return event;
  };
  const answer = (text: string): void => serve({ type: "transcript", seq: 0, ok: true, text });

  beforeEach(async () => {
    vi.stubGlobal("MediaRecorder", FakeRecorder);
    vi.stubGlobal("navigator", {
      ...navigator,
      userAgent: "test",
      mediaDevices: { getUserMedia: async () => ({ getTracks: () => [{ stop: () => {} }] }) },
    });
    settings.speechEnabled = settings.speechReady = true;
    await settled();
  });
  const speak = async (): Promise<void> => {
    await key("keydown", " ");
    await key("keyup", " ");
    expect(dictation.holding).toBe(true);
    await key("keydown", " ");
    await vi.waitFor(() => expect(sent("transcribe")).toHaveLength(1));
  };

  it("that come back late are the chat's they were spoken in", async () => {
    box().value = "Dear all,";
    box().dispatchEvent(new Event("input", { bubbles: true }));
    await speak();
    await go(OTHER);
    answer("we meet at nine");
    await settled();
    expect(box().value).toBe("");
    await go(OLD);
    expect(box().value).toBe("Dear all, we meet at nine");
  });

  it("spoken while a chat opens are the new chat's", async () => {
    newSession();
    await settled();
    await speak();
    answer("we meet at nine");
    await open();
    expect(box().value).toBe("we meet at nine");
    await go(OLD);
    expect(box().value).toBe("");
  });

  it("start with a key and end with the next one, or when a held one is let go", async () => {
    const down = await key("keydown", "Enter");
    expect(down.defaultPrevented).toBe(true);
    expect(dictation.holding).toBe(true);
    expect(mic().getAttribute("aria-label")).toBe("Press again to transcribe");
    await key("keyup", "Enter");
    expect(dictation.holding).toBe(true);
    await key("keydown", "Enter");
    expect(dictation.holding).toBe(false);
    await vi.waitFor(() => expect(sent("transcribe")).toHaveLength(1));
    await key("keyup", "Enter");
    answer("one");
    await settled();

    await key("keydown", " ");
    await key("keydown", " ", true);
    expect(dictation.holding).toBe(true);
    await key("keyup", " ");
    expect(dictation.holding).toBe(false);
    await vi.waitFor(() => expect(sent("transcribe")).toHaveLength(2));
  });

  it("start with a screen reader's press, and only once with the pointer's", async () => {
    mic().dispatchEvent(new MouseEvent("click", { bubbles: true, detail: 1 }));
    await settled();
    expect(dictation.holding).toBe(false);
    mic().click();
    await settled();
    expect(dictation.holding).toBe(true);
  });

  it("say in plain sight why there are none, until the next message", async () => {
    vi.stubGlobal("navigator", { userAgent: "test", mediaDevices: { getUserMedia: async () => Promise.reject(new Error("no")) } });
    await key("keydown", " ");
    const line = document.querySelector('[data-part~="composer-refusal"]')!;
    expect(line.textContent).toBe("Microphone permission was denied.");
    expect(line.getAttribute("role")).toBe("status");
    box().value = "Hello";
    box().dispatchEvent(new Event("input", { bubbles: true }));
    box().dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    flushSync();
    expect(document.querySelector('[data-part~="composer-refusal"]')).toBeNull();
  });
});
