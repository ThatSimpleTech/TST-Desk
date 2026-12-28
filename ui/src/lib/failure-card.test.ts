// @vitest-environment jsdom
//
// TD-5530: a model call that failed was written into the chat as something
// the agent said ("I encountered an error: …"), and its fix sat in Settings.
// Now the turn ends in a card with the button that fixes it, and the waiting
// message goes out again by itself. The chat pane is mounted for real; only
// the socket is faked.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
  handlers: new Set<(event: DaemonEventUnion) => void>(),
  sent: [] as Record<string, unknown>[],
}));

vi.mock("./connection-status.svelte.js", async (importOriginal) => {
  const real = await importOriginal<typeof import("./connection-status.svelte.js")>();
  const listen = (handler: (event: DaemonEventUnion) => void) => {
    mocks.handlers.add(handler);
    return () => mocks.handlers.delete(handler);
  };
  return {
    ...real,
    onDaemonEvent: listen,
    onEvent: listen,
    sendToDaemon: (msg: ClientMessageUnion) => (mocks.sent.push(msg as unknown as Record<string, unknown>), true),
    attachToSession: () => {},
    detachFromSession: () => {},
  };
});

import ChatPane from "./components/chat/ChatPane.svelte";
import { chat } from "./chat-store.svelte.js";
import { ws } from "./connection-status.svelte.js";
import { onboarding, resetOnboarding, start as startOnboarding } from "./onboarding.svelte.js";
import { hub } from "./hub.svelte.js";
import { setPendingNew } from "./pending-new-session";
import { ingestEvent, bindClient, session } from "./session-status.svelte.js";
import { settings } from "./settings.svelte.js";
import { selectRow, startSessions } from "./sessions.svelte.js";

let app: ReturnType<typeof mount> | null = null;
let stops: (() => void)[] = [];
let seq = 1;

const CHAT = {
  session_id: "s1",
  workspace_path: "/workspace",
  state: "running",
  created_at: "2026-11-04T10:00:00Z",
  updated_at: "2026-11-04T10:00:00Z",
  event_count: 0,
  archived: false,
  starred: false,
};

/** Hand an event to the stores as the connection does, `session-status` too. */
function emit(event: Record<string, unknown>): void {
  seq += 1;
  const full = { session_id: "s1", seq, ...event } as DaemonEventUnion;
  ingestEvent(full);
  for (const handler of [...mocks.handlers]) handler(full);
  flushSync();
}

function tier(preset: string): void {
  emit({ type: "tier_state", tier: "brain", override: null, model_slugs: { brain: "m" }, preset, hosts: {} });
}

async function open(): Promise<void> {
  app = mount(ChatPane, { target: document.body });
  flushSync();
  emit({ type: "session_list", sessions: [CHAT] });
  tier("house");
  emit({ type: "replay_done" });
  await tick();
}

function ask(content = "plan the trip"): void {
  emit({ type: "user_turn", turn_id: "t1", content });
}

const FAILURE = { detail: "The sentence from the engine.", raw: '{"error":"RAW"}', model: "big-model", host: "models.example:4000", credential: "tower" };

function fail(error_code: string, failure: object | null = FAILURE): void {
  emit({ type: "turn_complete", tokens: 0, cost: 0, tier: "brain", duration: 1, failed: true, error_code, failure });
}

const card = (): HTMLElement | null => document.querySelector<HTMLElement>(".failure-card");
const buttons = (): string[] =>
  [...(card()?.querySelectorAll<HTMLButtonElement>("button") ?? [])].map((b) => b.textContent?.trim() ?? "");
const sentOf = (type: string): Record<string, unknown>[] => mocks.sent.filter((m) => m.type === type);

function press(label: string, root: ParentNode = document): void {
  const found = [...root.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent?.trim().startsWith(label));
  if (found === undefined) throw new Error(`no button "${label}" in: ${root.textContent}`);
  expect(found.disabled).toBe(false);
  found.click();
  flushSync();
}

/** Put a key in on the card and press Save. */
function enterKey(key: string): void {
  press("Enter a new key", card()!);
  const field = card()!.querySelector<HTMLInputElement>('input[type="password"]')!;
  field.value = key;
  field.dispatchEvent(new Event("input", { bubbles: true }));
  flushSync();
  press("Save and send", card()!);
}

/** The turn runs again and is answered: no card, one reply. */
function answered(): void {
  emit({ type: "turn_retried", turn_id: "t1" });
  expect(card()).toBeNull();
  expect(chat.awaitingFirstToken).toBe(true);
  emit({ type: "assistant_delta", delta: "Here is the plan.", response_id: "r1" });
  emit({ type: "turn_complete", tokens: 1, cost: 0, tier: "brain", duration: 1, failed: false, error_code: null });
  expect(card()).toBeNull();
  expect(chat.messages.map((m) => [m.role, m.text])).toEqual([
    ["user", "plan the trip"],
    ["assistant", "Here is the plan."],
  ]);
}

beforeEach(() => {
  mocks.handlers.clear();
  mocks.sent.length = 0;
  const data = new Map<string, string>();
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => data.get(key) ?? null,
      setItem: (key: string, value: string) => void data.set(key, value),
      removeItem: (key: string) => void data.delete(key),
      clear: () => data.clear(),
      key: (index: number) => [...data.keys()][index] ?? null,
      get length() {
        return data.size;
      },
    },
  });
  if (typeof globalThis.ResizeObserver === "undefined") {
    globalThis.ResizeObserver = class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    } as unknown as typeof ResizeObserver;
  }
  // The list draws only the rows its height has room for, and jsdom has none.
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(800);
  bindClient({ send: (m: Record<string, unknown>) => (mocks.sent.push(m), true) } as never);
  ws.state = "connected";
  resetOnboarding();
  settings.hasModel = true;
  settings.presets = ["house", "spare", "grok"];
  settings.presetLabels = { house: "House", spare: "Spare", grok: "Grok" };
  settings.presetEngines = { grok: "grok" };
  settings.activePreset = "house";
  settings.engine = "native";
  hub.retryTurn = true;
  stops = [startOnboarding(), startSessions()];
});

afterEach(() => {
  if (app !== null) unmount(app);
  app = null;
  for (const stop of stops) stop();
  bindClient(null);
  ws.state = "disconnected";
  setPendingNew(null);
  session.sessionId = null;
  session.engine = null;
  settings.presets = [];
  vi.restoreAllMocks();
});

describe("a turn that failed at the provider", () => {
  it("wrong key: a new key goes in on the card, and the message is answered", async () => {
    await open();
    ask();
    fail("auth_failed");

    expect(chat.messages.map((m) => m.role)).toEqual(["user"]); // nothing the agent said
    expect(card()?.textContent).toContain("The provider refused your key");
    expect(buttons()).toEqual(["Enter a new key", "Use another model", "Try again"]);

    press("Enter a new key", card()!);
    const field = card()!.querySelector<HTMLInputElement>('input[type="password"]')!;
    field.value = "sk-new";
    field.dispatchEvent(new Event("input", { bubbles: true }));
    flushSync();
    press("Save and send", card()!);
    expect(sentOf("set_api_key")).toEqual([{ type: "set_api_key", api_key: "sk-new", credential: "tower" }]);
    expect(sentOf("retry_turn")).toEqual([]); // not before the key is stored

    emit({ type: "setup_state", has_api_key: true, presets: ["house"], active_preset: "house" });
    expect(sentOf("retry_turn")).toEqual([{ type: "retry_turn", session_id: "s1" }]);
    answered();
  });

  it("only the key's own answer counts: another change or error in between is not it", async () => {
    await open();
    ask();
    fail("auth_failed");
    // This engine names what it answers (TD-5537).
    emit({ type: "setup_state", in_reply_to: null, has_api_key: true, presets: ["house"], active_preset: "house" });
    press("Enter a new key", card()!);
    const field = card()!.querySelector<HTMLInputElement>('input[type="password"]')!;
    field.value = "sk-new";
    field.dispatchEvent(new Event("input", { bubbles: true }));
    flushSync();
    press("Save and send", card()!);
    emit({ type: "setup_state", in_reply_to: null, has_api_key: true, presets: ["house"], active_preset: "house" });
    expect(sentOf("retry_turn")).toEqual([]);
    emit({ type: "error", session_id: null, code: "bad_request", message: "Something else went wrong." });
    expect(card()?.textContent).not.toContain("Something else went wrong.");
    emit({ type: "setup_state", in_reply_to: "set_api_key", has_api_key: true, presets: ["house"], active_preset: "house" });
    expect(sentOf("retry_turn")).toHaveLength(1);
  });

  it("the key field brings the end of the card with it on a low window", async () => {
    await open();
    ask();
    fail("auth_failed");
    const foot = card()!.querySelector("details")!;
    const brought = vi.fn();
    foot.scrollIntoView = brought;
    press("Enter a new key", card()!);
    expect(document.activeElement).toBe(card()!.querySelector('input[type="password"]'));
    expect(brought).toHaveBeenCalledWith({ block: "nearest" });
  });

  it("a key that was not saved says why on the card and sends nothing", async () => {
    await open();
    ask();
    fail("missing_api_key");
    press("Enter a new key", card()!);
    const field = card()!.querySelector<HTMLInputElement>('input[type="password"]')!;
    field.value = "sk-new";
    field.dispatchEvent(new Event("input", { bubbles: true }));
    flushSync();
    press("Save and send", card()!);
    emit({ type: "error", session_id: null, code: "keychain_locked", message: "Unlock the keychain first." });
    expect(card()?.textContent).toContain("Unlock the keychain first.");
    expect(sentOf("retry_turn")).toEqual([]);
  });

  it("missing model: the picker opens from the card, and the pick sends the message", async () => {
    await open();
    ask();
    fail("not_found");
    expect(buttons()).toEqual(["Pick another model", "Try again"]);

    press("Pick another model", card()!);
    const menu = document.querySelector('[role="menu"]')!;
    press("Spare", menu);
    expect(sentOf("switch_preset")).toHaveLength(1);
    expect(sentOf("retry_turn")).toEqual([]);
    tier("spare");
    expect(sentOf("retry_turn")).toEqual([{ type: "retry_turn", session_id: "s1" }]);
    answered();
  });

  it("a picker closed without a pick sends nothing when the model changes later", async () => {
    await open();
    ask();
    fail("not_found");
    press("Pick another model", card()!);
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    flushSync();
    tier("spare");
    expect(sentOf("retry_turn")).toEqual([]);
  });

  it("a model that needs a new chat takes the message there", async () => {
    await open();
    emit({ type: "session_list", sessions: [CHAT, { ...CHAT, session_id: "s9" }] });
    session.engine = "native";
    ask();
    fail("not_found");
    press("Pick another model", card()!);
    press("Grok", document.querySelector('[role="menu"]')!);
    expect(sentOf("new_session")).toEqual([{ type: "new_session", session_id: "s1", preset: "grok" }]);
    // Another chat at work reports itself first: it is not the new one.
    emit({ type: "session_state", session_id: "s9", state: "awaiting_approval" });
    expect(chat.sessionId).toBe("s1");
    expect(sentOf("user_message")).toEqual([]);
    emit({ type: "session_state", session_id: "s2", state: "running" });
    expect(chat.sessionId).toBe("s2");
    expect(sentOf("user_message").map((m) => [m.session_id, m.content])).toEqual([["s2", "plan the trip"]]);
  });

  it("a model the organisation blocks: says so, and another one sends the message", async () => {
    await open();
    ask();
    fail("managed_by_policy");
    expect(card()?.textContent).toContain("Your organisation does not allow this model");
    expect(card()?.textContent).not.toContain("key");
    expect(buttons()).toEqual(["Pick another model"]);
    press("Pick another model", card()!);
    press("Spare", document.querySelector('[role="menu"]')!);
    tier("spare");
    expect(sentOf("retry_turn")).toHaveLength(1);
    answered();
  });

  it("a locked key store: says how to unlock it, not that the key is missing", async () => {
    await open();
    ask();
    fail("keychain_locked");
    expect(card()?.textContent).toContain("The key store is locked");
    expect(card()?.querySelector(".body")?.textContent).toBe("The sentence from the engine.");
    expect(buttons()).toEqual(["Try again", "Use another model"]);
    press("Try again", card()!);
    answered();
  });

  describe("the Grok program is not on this computer (TD-5536)", () => {
    const gone = (): void =>
      fail("grok_not_found", { detail: "Grok CLI not found.", raw: "", model: "", host: "", credential: "" });

    it("one message, whose button answers on the built-in engine", async () => {
      settings.engine = "grok";
      await open();
      session.engine = "grok";
      ask();
      gone();
      expect(card()?.textContent).toContain("Grok Build is not on this computer");
      expect(buttons()).toEqual(["Use the built-in engine", "Try again"]);

      press("Use the built-in engine", card()!);
      expect(sentOf("set_engine")).toEqual([{ type: "set_engine", kind: "native" }]);
      expect(sentOf("new_session")).toEqual([]); // not before the engine changed
      emit({ type: "setup_state", has_api_key: true, has_model: true, engine: "native", preset_engines: { grok: "grok" }, presets: ["house", "spare", "grok"], active_preset: "house" });
      // A chat keeps the engine it began on, so the message goes to a new one.
      expect(sentOf("new_session")).toEqual([{ type: "new_session", session_id: "s1", preset: "house" }]);
      emit({ type: "session_state", session_id: "s2", state: "running" });
      expect(sentOf("user_message").map((m) => [m.session_id, m.content])).toEqual([["s2", "plan the trip"]]);
    });

    it("a message with files says why it cannot go out again by itself", async () => {
      await open();
      session.engine = "grok";
      emit({ type: "user_turn", turn_id: "t1", content: "read this", attachments: [{ name: "a.pdf", media_type: "application/pdf", size: 3 }] });
      gone();
      press("Try again", card()!);
      expect(mocks.sent.filter((m) => m.type === "user_message" || m.type === "fork_message")).toEqual([]);
      expect(card()?.querySelector('[role="alert"]')?.textContent).toContain("files");
    });

    it("says so when another new chat is still opening", async () => {
      settings.engine = "native";
      await open();
      session.engine = "grok";
      ask();
      gone();
      setPendingNew("s1", ["s1"]);
      press("Use the built-in engine", card()!);
      expect(sentOf("new_session")).toEqual([]);
      expect(card()?.querySelector('[role="alert"]')?.textContent).toContain("still opening");
    });

    it("a model that runs on Grok is left for one that does not", async () => {
      settings.engine = "native";
      settings.activePreset = "grok";
      await open();
      session.engine = "grok";
      ask();
      gone();
      press("Use the built-in engine", card()!);
      expect(sentOf("set_engine")).toEqual([]);
      expect(sentOf("new_session")).toEqual([{ type: "new_session", session_id: "s1", preset: "house" }]);
      // Later chats too, or the next one would meet the missing program again.
      expect(sentOf("switch_preset")).toEqual([{ type: "switch_preset", name: "house", make_default: true }]);
    });

    it("an engine the organisation holds says why on the card", async () => {
      settings.engine = "grok";
      await open();
      session.engine = "grok";
      ask();
      gone();
      press("Use the built-in engine", card()!);
      emit({ type: "error", session_id: null, code: "managed_by_policy", message: "Your organisation sets this.", in_reply_to: "set_engine" });
      expect(card()?.textContent).toContain("Your organisation sets this.");
      expect(sentOf("new_session")).toEqual([]);
    });

    it("with no other model yet, the button adds one and the message goes to it", async () => {
      settings.engine = "native";
      settings.presets = ["grok"];
      settings.activePreset = "grok";
      settings.hasModel = false;
      await open();
      session.engine = "grok";
      ask();
      gone();
      press("Use the built-in engine", card()!);
      expect(onboarding.open).toBe(true);
      onboarding.model.adding = true;
      emit({ type: "setup_state", has_api_key: true, has_model: true, preset_engines: { grok: "grok" }, presets: ["grok", "mine"], active_preset: "mine" });
      expect(sentOf("new_session")).toEqual([{ type: "new_session", session_id: "s1", preset: "mine" }]);
    });

    it("installed since: Try again sends the message once more", async () => {
      await open();
      session.engine = "grok";
      ask();
      gone();
      press("Try again", card()!);
      // Grok keeps its own copy of the chat: the engine can't run its turn again.
      expect(sentOf("retry_turn")).toEqual([]);
      expect(sentOf("fork_from").length + sentOf("user_message").length).toBe(1);
    });
  });

  it("a picture the model can't see: the app says why, on the card, with nothing to press (TD-5581)", async () => {
    await open();
    ask();
    fail("attachment_no_vision", { detail: "The 1 attached image was not sent. Then attach it again.", raw: "", model: "", host: "", credential: "" });
    expect(card()!.textContent).toContain("This model can't see pictures");
    expect(card()!.querySelector(".body")!.textContent).toContain("Then attach it again.");
    expect(buttons()).toEqual([]);
    expect(chat.messages.filter((m) => m.role === "assistant" && m.text !== "")).toEqual([]);
  });

  it("no credit: another model or the same one again", async () => {
    await open();
    ask();
    fail("insufficient_credits");
    expect(card()?.textContent).toContain("no credit left");
    expect(buttons()).toEqual(["Use another model", "Try again"]);
    press("Try again", card()!);
    expect(sentOf("retry_turn")).toHaveLength(1);
    answered();
  });

  it("server off: counts the tries while it waits, then offers to try again", async () => {
    await open();
    ask();
    const status = (): string => document.querySelector(".turn-status")?.textContent ?? "";
    emit({ type: "provider_retry", attempt: 2, of: 4, code: "connection_error" });
    expect(status()).toContain("Trying again (2 of 4)");
    emit({ type: "provider_retry", attempt: 3, of: 4, code: "connection_error" });
    expect(status()).toContain("Trying again (3 of 4)");
    fail("connection_error");
    expect(status()).not.toContain("Trying again");
    expect(card()?.textContent).toContain("models.example:4000");
    expect(buttons()).toEqual(["Try again", "Use another model"]);
    press("Try again", card()!);
    answered();
  });

  it("no model at all: adding one moves the chat to it and sends the message", async () => {
    settings.hasModel = false;
    await open();
    ask();
    fail("missing_api_key");
    expect(buttons()).toEqual(["Add a model"]);
    press("Add a model", card()!);
    expect(onboarding.open).toBe(true);
    onboarding.model.adding = true;
    emit({ type: "setup_state", has_api_key: true, has_model: true, presets: ["mine"], active_preset: "mine" });
    expect(sentOf("switch_preset")).toEqual([
      { type: "switch_preset", name: "mine", session_id: "s1", make_default: false },
    ]);
    tier("mine");
    expect(sentOf("retry_turn")).toHaveLength(1);
  });

  it("keeps the provider's own words behind Details", async () => {
    await open();
    ask();
    fail("server_error");
    const details = card()!.querySelector("details")!;
    expect(details.open).toBe(false);
    expect(details.textContent).toContain("RAW");
    expect(details.textContent).toContain("The sentence from the engine.");
    details.remove();
    expect(card()!.textContent).not.toContain("RAW");
  });

  it("an old chat's failure line becomes the card, without the agent saying it", async () => {
    await open();
    ask();
    emit({ type: "assistant_delta", delta: "Half an answer. " });
    emit({ type: "assistant_delta", delta: "I encountered an error: Old words." });
    fail("server_error", null);
    expect(chat.messages.map((m) => m.text)).toEqual(["plan the trip", "Half an answer. "]);
    expect(card()!.querySelector("details")!.textContent).toContain("Old words.");
    press("Try again", card()!);
    expect(sentOf("retry_turn")).toHaveLength(1);
  });

  it("on an engine from before the card, the buttons send the message once more", async () => {
    hub.retryTurn = false;
    await open();
    ask();
    emit({ type: "assistant_delta", delta: "I encountered an error: Old words." });
    fail("auth_failed", null);
    enterKey("sk-new");
    emit({ type: "setup_state", has_api_key: true, presets: ["house"], active_preset: "house" });
    expect(sentOf("retry_turn")).toHaveLength(0);
    expect([...sentOf("fork_from"), ...sentOf("user_message")]).toMatchObject([
      { session_id: "s1", content: "plan the trip" },
    ]);
  });

  it("why a fix failed stands on that chat's card only, and goes with the next message", async () => {
    await open();
    emit({ type: "session_list", sessions: [CHAT, { ...CHAT, session_id: "s2" }] });
    ask();
    fail("auth_failed");
    enterKey("sk-new");
    emit({ type: "error", session_id: null, code: "keychain_locked", message: "The key store is locked." });
    expect(card()!.textContent).toContain("The key store is locked.");

    selectRow("s2");
    emit({ type: "user_turn", session_id: "s2", turn_id: "t9", content: "another question" });
    emit({ type: "turn_complete", session_id: "s2", tokens: 0, cost: 0, tier: "brain", duration: 1, failed: true, error_code: "insufficient_credits", failure: FAILURE });
    emit({ type: "replay_done", session_id: "s2" });
    expect(card()!.textContent).toContain("Details");
    expect(card()!.textContent).not.toContain("The key store is locked.");

    selectRow("s1");
    ask("plan it again");
    fail("server_error");
    emit({ type: "replay_done" });
    expect(card()!.textContent).toContain("Details");
    expect(card()!.textContent).not.toContain("The key store is locked.");
  });

  it("a model that fails right after the hand-over: the card is the last thing, with its buttons", async () => {
    await open();
    ask();
    emit({ type: "assistant_model", response_id: "r1", tier: "brain", model: "big" });
    emit({ type: "assistant_delta", delta: "Here is a start.", response_id: "r1" });
    emit({ type: "assistant_model", response_id: "r2", tier: "worker", model: "small" });
    fail("server_error");
    expect(chat.messages.map((m) => m.failure !== undefined)).toEqual([false, false, true]);
    expect(buttons()).toContain("Try again");
  });

  it("the same in an old chat, whose row for the failure held nothing else", async () => {
    await open();
    ask();
    emit({ type: "assistant_model", response_id: "r1", tier: "brain", model: "big" });
    emit({ type: "assistant_delta", delta: "Here is a start.", response_id: "r1" });
    emit({ type: "assistant_model", response_id: "r2", tier: "worker", model: "small" });
    emit({ type: "assistant_delta", delta: "I encountered an error: Old words." });
    fail("server_error", null);
    expect(chat.messages).toHaveLength(3);
    press("Try again", card()!);
    expect(sentOf("retry_turn")).toHaveLength(1);
  });

  it("a turn that failed on its checks keeps every word the agent wrote", async () => {
    await open();
    ask();
    const words = "The log says: I encountered an error: disk full. I freed some space.";
    emit({ type: "assistant_delta", delta: words });
    fail("stop_check_failed", null);
    expect(chat.messages.at(-1)?.text).toBe(words);
    expect(card()).toBeNull();
  });

  it("an earlier failure keeps its words but not its buttons", async () => {
    await open();
    ask();
    fail("server_error");
    emit({ type: "user_turn", turn_id: "t2", content: "never mind" });
    emit({ type: "assistant_delta", delta: "Fine.", response_id: "r2" });
    emit({ type: "turn_complete", tokens: 1, cost: 0, tier: "brain", duration: 1, failed: false, error_code: null });
    expect(card()?.textContent).toContain("The provider had a problem");
    expect(buttons()).toEqual([]);
  });
});

describe("the message box while the engine is away (old:UI-07)", () => {
  it("can be written in; only Send is held, and the draft stays", async () => {
    await open();
    ws.state = "disconnected";
    flushSync();
    const box = document.querySelector<HTMLTextAreaElement>(".composer textarea")!;
    expect(box.disabled).toBe(false);
    box.value = "written while away";
    box.dispatchEvent(new Event("input", { bubbles: true }));
    flushSync();
    const send = document.querySelector<HTMLButtonElement>(".composer .send")!;
    expect(send.disabled).toBe(true);
    expect(send.title).toBe("Reconnecting - your message will stay here");
    mocks.sent.length = 0;
    box.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    flushSync();
    expect(sentOf("user_message")).toEqual([]);
    expect(box.value).toBe("written while away");
    expect(document.querySelector(".turn-status")?.textContent).toContain("your message will stay here");

    ws.state = "connected";
    flushSync();
    expect(box.value).toBe("written while away");
    expect(send.disabled).toBe(false);
  });
});
