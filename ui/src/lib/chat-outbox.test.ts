// TD-5508 (UI-01): a message the person sends is never lost. The window keeps
// it until the engine names its id, sends it again after a reconnect, and the
// chat never says Working for one the engine does not have.

import { describe, expect, it } from "vitest";
import { FILES_NOT_KEPT, NOT_CONFIRMED, STOPPED_UNSENT } from "./chat-delivery";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import { createMessageOutbox, forgetChat } from "./message-outbox";
import type { FileShelf } from "./outbox-files";
import type { NewAttachment } from "./attachments";
import type { ClientMessageUnion, DaemonEventUnion, SetPlan, UserMessage } from "./protocol";

const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const png: NewAttachment = { name: "chart.png", size: 4, content_b64: "AAAA" };

/** What outlives a page: localStorage and the IndexedDB shelf. */
function disk() {
  const kv = new Map<string, string>();
  const storage = {
    get length() {
      return kv.size;
    },
    key: (i: number) => [...kv.keys()][i] ?? null,
    getItem: (k: string) => kv.get(k) ?? null,
    setItem: (k: string, v: string) => void kv.set(k, v),
    removeItem: (k: string) => void kv.delete(k),
    clear: () => kv.clear(),
  } as Storage;
  const files = new Map<string, NewAttachment[]>();
  const shelf: FileShelf = {
    put: (id, list) => void files.set(id, [...list]),
    get: async (id) => files.get(id) ?? null,
    drop: (id) => void files.delete(id),
  };
  return { storage, shelf, kv, files };
}

type Disk = ReturnType<typeof disk>;

function row(id: string) {
  return {
    session_id: id,
    workspace_path: "/workspace",
    state: "idle",
    created_at: "2026-10-20T10:00:00Z",
    updated_at: "2026-10-20T10:00:00Z",
    event_count: 0,
    archived: false,
    starred: false,
  };
}

/** One page: a store on a fake socket. `engine.ids` is what the engine this
 *  window talks to says at the handshake. */
function page(on: Disk, engine = { ids: true }, session = "s1") {
  const sent: ClientMessageUnion[] = [];
  const again: UserMessage[] = [];
  const plans: SetPlan[] = [];
  let up = true;
  const deps: ChatDeps = {
    send: (msg) => {
      if (up) sent.push(msg);
      return up;
    },
    resend: (msg) => {
      if (!up) return false;
      if (msg.type === "set_plan") plans.push(msg);
      else again.push(msg);
      return true;
    },
    engineKnowsIds: () => engine.ids,
    attach: () => {},
    detach: () => {},
    drafts: { restore: () => "", schedule: () => {}, flush: () => {} },
    outbox: createMessageOutbox(() => on.storage, on.shelf),
  };
  const state = createChatState();
  const store = createChatStore(deps, state);
  const apply = (event: object) => store.applyEvent({ seq: 1, session_id: session, ...event } as DaemonEventUnion);
  return {
    store,
    state,
    sent,
    again,
    plans,
    apply,
    open: () => {
      apply({ type: "session_list", sessions: [row(session)] });
      // The pane binds this computer's newest by itself, a paired one's not.
      store.selectSession(session, "idle");
    },
    replayDone: (ids = engine.ids) => apply({ type: "replay_done", message_ids: ids }),
    drop: () => void (up = false),
    /** The socket is back: the handshake, before any replay. */
    back: () => {
      up = true;
      store.reconnected();
    },
    messages: () => sent.filter((m): m is UserMessage => m.type === "user_message"),
    bubbles: () => state.messages.filter((m) => m.role === "user").map((m) => m.text),
  };
}

type Page = ReturnType<typeof page>;

function opened(on: Disk = disk(), engine = { ids: true }, session = "s1"): Page {
  const p = page(on, engine, session);
  p.open();
  p.replayDone();
  return p;
}

/** Let the file reads after a reload finish. */
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

function turn(p: Page, id: string, text: string): void {
  p.apply({ type: "user_turn", turn_id: id, content: text, seq: 5 });
}

describe("a message the engine never got", () => {
  it("goes out again with the same id after the reconnect, and shows once", () => {
    const p = opened();
    expect(p.store.sendUserMessage("second")).toBe(true);
    const [first] = p.messages();
    expect(first.message_id).toMatch(UUID);
    expect(p.state.undelivered).toBe(true);

    p.drop();
    p.back();
    expect(p.again).toEqual([first]);
    p.replayDone();
    expect(p.again).toHaveLength(1);

    p.apply({ type: "user_message_accepted", message_id: first.message_id });
    expect(p.state.undelivered).toBe(false);
    turn(p, first.message_id as string, "second");
    expect(p.bubbles()).toEqual(["second"]);

    p.drop();
    p.back();
    expect(p.again).toHaveLength(1);
  });

  it("keeps the order, the files and how each one was sent", () => {
    const p = opened();
    p.store.sendUserMessage("one", [png]);
    p.apply({ type: "user_message_accepted", message_id: p.messages()[0].message_id });
    turn(p, p.messages()[0].message_id as string, "one");
    p.store.sendUserMessage("two");
    p.store.sendQueuedNow(p.state.queued[0].id);
    p.store.sendUserMessage("", [png]);
    p.store.sendQueuedNow(p.state.queued[1].id);

    p.drop();
    p.back();
    expect(p.again).toEqual(p.messages().slice(1));
    expect(p.again.map((m) => [m.content, m.steer, m.attachments?.length])).toEqual([
      ["two", true, undefined],
      ["", undefined, 1],
    ]);
    // The strip still shows the one that joins the running turn, once.
    p.replayDone();
    expect(p.state.queued.map((q) => [q.text, q.waiting])).toEqual([["two", true]]);
  });

  it("comes back to the composer, not to Working, when it is refused", () => {
    const p = opened();
    p.store.sendUserMessage("first");
    p.store.sendUserMessage("second");
    const [first] = p.messages();
    p.apply({
      type: "error",
      code: "daemon_draining",
      message: "Restarting.",
      in_reply_to: "user_message",
      message_id: first.message_id,
    });
    // Named by its id: not the newest one.
    expect(p.state.draft).toBe("first");
    expect(p.bubbles()).toEqual(["second"]);
    p.drop();
    p.back();
    expect(p.again.map((m) => m.content)).toEqual(["second"]);
  });

  it("given with /plan has plan mode turned on again before it", () => {
    const p = opened();
    p.store.sendUserMessage("look first", [], true);
    p.drop();
    p.back();
    expect(p.plans).toEqual([{ type: "set_plan", session_id: "s1", on: true }]);
    expect(p.again.map((m) => m.content)).toEqual(["look first"]);
  });

  it("is not sent after Stop: it goes back to the composer", () => {
    const p = opened();
    p.store.sendUserMessage("delete it all");
    p.store.cancelTurn();
    p.drop();
    p.back();
    p.replayDone();
    expect(p.again).toEqual([]);
    expect(p.state.draft).toBe("delete it all");
    expect(p.state.refusedSend?.message).toBe(STOPPED_UNSENT);
    expect(p.state.undelivered).toBe(false);
  });
});

describe("a message the engine had saved", () => {
  it("shows once when only the confirmation was lost", () => {
    const p = opened();
    p.store.sendUserMessage("hello");
    const id = p.messages()[0].message_id as string;
    p.drop();
    p.back();
    // The replay brings its turn, then what is left of an earlier one.
    p.apply({ type: "assistant_delta", delta: "earlier", seq: 4 });
    turn(p, id, "hello");
    p.replayDone();
    expect(p.state.messages.map((m) => m.role)).toEqual(["assistant", "user"]);
    expect(p.bubbles()).toEqual(["hello"]);
    expect(p.state.undelivered).toBe(false);
  });

  it("is a held row, not Working, when a restart held it", () => {
    const p = opened();
    p.store.sendUserMessage("held one");
    const id = p.messages()[0].message_id as string;
    p.drop();
    p.back();
    p.apply({
      type: "queued_messages",
      messages: [{ queued_id: id, content: "held one", images_dropped: 0 }],
    });
    p.replayDone();
    expect(p.state.held.map((h) => h.id)).toEqual([id]);
    expect(p.bubbles()).toEqual([]);
    expect(p.state.awaitingFirstToken).toBe(false);
  });
});

describe("a page reload while a message is unconfirmed", () => {
  it("sends it again and shows its bubble", () => {
    const on = disk();
    const before = opened(on);
    before.store.sendUserMessage("do not lose me");
    const [first] = before.messages();

    const after = page(on);
    after.back();
    expect(after.again).toEqual([first]);
    after.open();
    after.replayDone();
    expect(after.bubbles()).toEqual(["do not lose me"]);
    expect(after.state.awaitingFirstToken).toBe(true);
    turn(after, first.message_id as string, "do not lose me");
    expect(after.bubbles()).toEqual(["do not lose me"]);
    expect(on.kv.size).toBe(0);
  });

  it("sends its files with it, and forgets them once confirmed", async () => {
    const on = disk();
    const before = opened(on);
    before.store.sendUserMessage("read it", [png]);
    const [first] = before.messages();

    const after = page(on);
    after.back();
    after.open();
    after.replayDone();
    await settle();
    expect(after.again[0]).toEqual(first);
    expect(after.state.messages[0].attachments?.map((f) => f.name)).toEqual(["chart.png"]);
    after.apply({ type: "user_message_accepted", message_id: first.message_id });
    expect([on.kv.size, on.files.size]).toEqual([0, 0]);
  });

  it("gives the text back and says so when the files were not kept", async () => {
    const on = disk();
    opened(on).store.sendUserMessage("read it", [png]);
    on.files.clear();

    const after = page(on);
    after.back();
    after.open();
    after.replayDone();
    await settle();
    expect(after.again).toEqual([]);
    expect(after.bubbles()).toEqual([]);
    expect(after.state.draft).toBe("read it");
    expect(after.state.refusedSend?.message).toContain(FILES_NOT_KEPT);
    expect(after.state.awaitingFirstToken).toBe(false);
  });

  it("puts one that joins the running turn back in the strip", async () => {
    const on = disk();
    const before = opened(on);
    turn(before, "t1", "from the phone");
    before.store.sendUserMessage("also this", [png]);
    before.store.sendQueuedNow(before.state.queued[0].id);

    const after = page(on);
    after.back();
    after.open();
    after.replayDone();
    await settle();
    expect(after.again.map((m) => m.steer)).toEqual([true]);
    expect(after.state.queued.map((q) => [q.text, q.waiting, q.attachments.length])).toEqual([
      ["also this", true, 1],
    ]);
  });
});

it("reads files back once, and keeps the order, when the replay ends meanwhile", async () => {
  const on = disk();
  const p = opened(on);
  p.store.sendUserMessage("one", [png]);
  p.store.sendUserMessage("two");
  const q = page(on);
  q.back();
  q.open();
  q.replayDone();
  await settle();
  await settle();
  expect(q.again.map((m) => m.content)).toEqual(["one", "two"]);
  expect(q.again[0].attachments).toHaveLength(1);
  expect(q.bubbles()).toEqual(["one", "two"]);
});

it("numbers a message by when its turn began, not by when it was sent", () => {
  const p = opened();
  p.store.sendUserMessage("mine");
  turn(p, "0a0a0a0a-1111-4222-8333-444444444444", "from the phone");
  const numbers = () => p.state.messages.filter((m) => m.role === "user").map((m) => [m.text, m.userIndex]);
  expect(numbers()).toEqual([
    ["mine", 1],
    ["from the phone", 0],
  ]);
  turn(p, p.messages()[0].message_id as string, "mine");
  expect(numbers()).toEqual([
    ["from the phone", 0],
    ["mine", 1],
  ]);
});

describe("a chat that is not open", () => {
  it("gets its message without being opened, and a refusal waits for it", () => {
    const p = opened();
    p.store.sendUserMessage("for s1");
    const [first] = p.messages();
    p.drop();
    p.store.selectSession("s2", "idle");
    p.back();
    expect(p.again).toEqual([first]);
    p.apply({
      type: "error",
      code: "daemon_draining",
      message: "Restarting.",
      in_reply_to: "user_message",
      message_id: first.message_id,
    });
    expect(p.state.draft).toBe("");

    p.store.selectSession("s1", "idle");
    p.replayDone();
    expect(p.state.draft).toBe("for s1");
    expect(p.state.refusedSend?.message).toBe("Restarting.");
  });

  it("on a paired computer waits until that computer says it knows ids", () => {
    const p = opened(disk(), { ids: true }, "s1:mch_0123456789ab");
    p.store.sendUserMessage("far away");
    p.drop();
    p.back();
    expect(p.again).toEqual([]);
    p.replayDone(true);
    expect(p.again).toEqual(p.messages());
    // The link between the computers dropped, not this socket.
    p.replayDone(true);
    expect(p.again).toHaveLength(2);
  });

  it("on a paired computer is not sent after Stop when only that link drops", () => {
    const p = opened(disk(), { ids: true }, "s1:mch_0123456789ab");
    p.store.sendUserMessage("far away");
    p.store.cancelTurn();
    p.replayDone(true);
    expect(p.again).toEqual([]);
    expect(p.state.draft).toBe("far away");
    expect(p.state.refusedSend?.message).toBe(STOPPED_UNSENT);
  });
});

it.each(["hello", "hello again"])("Retry and Edit keep one row for a message sent here (%s)", (text) => {
  const p = opened();
  p.store.sendUserMessage("hello");
  const id = p.messages()[0].message_id as string;
  p.apply({ type: "user_message_accepted", message_id: id });
  turn(p, id, "hello");
  p.apply({ type: "session_state", state: "idle" });

  expect(p.store.forkFrom(0, text)).toBe(true);
  p.apply({ type: "conversation_reset", user_index: 0, sibling_index: 1, sibling_count: 2, content: text });
  turn(p, "0b0b0b0b-1111-4222-8333-444444444444", text);
  expect(p.bubbles()).toEqual([text]);
});

it("goes with its chat, files too, when the person deletes the chat", () => {
  const on = disk();
  const p = opened(on);
  p.store.sendUserMessage("in the deleted chat", [png]);
  const other = opened(on, { ids: true }, "s2");
  other.store.sendUserMessage("in another chat");
  p.drop();

  forgetChat("s1", createMessageOutbox(() => on.storage, on.shelf));

  expect([...on.kv.values()].join()).not.toContain("in the deleted chat");
  expect(on.files.size).toBe(0);
  p.back();
  expect(p.again.map((m) => m.content)).toEqual(["in another chat"]);
});

describe("an engine that knows nothing of ids", () => {
  it("is never sent a second copy: a lost message goes back to the composer", () => {
    const p = opened(disk(), { ids: false });
    p.store.sendUserMessage("second", [png]);
    p.drop();
    p.back();
    p.replayDone();
    expect(p.again).toEqual([]);
    expect(p.bubbles()).toEqual([]);
    expect(p.state.draft).toBe("second");
    expect(p.state.refusedSend).toMatchObject({ files: [png], message: NOT_CONFIRMED });
    expect(p.state.awaitingFirstToken).toBe(false);
  });

  it("keeps one whose turn began, told by its text", () => {
    const p = opened(disk(), { ids: false });
    p.store.sendUserMessage("hello");
    turn(p, "engine-made", "hello");
    p.drop();
    p.back();
    p.replayDone();
    expect(p.bubbles()).toEqual(["hello"]);
    expect(p.state.draft).toBe("");
  });

  it("leaves one that waits for the running turn where it is, as before", () => {
    const p = opened(disk(), { ids: false });
    turn(p, "t1", "go");
    p.store.sendUserMessage("also this");
    p.store.sendQueuedNow(p.state.queued[0].id);
    p.drop();
    p.back();
    p.replayDone();
    expect(p.state.queued.map((q) => [q.text, q.waiting])).toEqual([["also this", true]]);
    expect(p.state.draft).toBe("");
  });

  it("on a paired computer, behind one that knows them, is told the same way", () => {
    const p = opened(disk(), { ids: true }, "s1:mch_0123456789ab");
    p.store.sendUserMessage("far away");
    p.drop();
    p.back();
    p.replayDone(false);
    expect(p.again).toEqual([]);
    expect(p.state.draft).toBe("far away");
  });
});

describe("a message an older engine answered", () => {
  const answered = (on: Disk): Page => {
    const p = opened(on, { ids: false });
    p.store.sendUserMessage("hello", [png]);
    turn(p, "t1", "hello");
    p.apply({ type: "turn_complete", turn_id: "t1", stop_reason: "stop" });
    return p;
  };

  it("is not kept any longer, nor its files", () => {
    const on = disk();
    answered(on);
    expect(on.kv.size).toBe(0);
    expect(on.files.size).toBe(0);
  });

  it("shows once when the chat is left and opened again", () => {
    const p = answered(disk());
    p.apply({ type: "session_list", sessions: [row("s1"), row("s2")] });
    p.store.selectSession("s2", "idle");
    p.store.selectSession("s1", "idle");
    turn(p, "t1", "hello");
    p.replayDone(false);
    expect(p.bubbles()).toEqual(["hello"]);
    expect(p.state.undelivered).toBe(false);
  });

  it("does not come back to the composer when the log no longer has its turn", async () => {
    const on = disk();
    answered(on);
    const q = page(on, { ids: false });
    q.open();
    q.apply({ type: "log_trimmed" });
    q.replayDone(false);
    await settle();
    expect(q.state.draft).toBe("");
    expect(q.state.refusedSend ?? null).toBeNull();
  });
});

describe("two windows on one chat", () => {
  it("the one that sent it is not needed: the other delivers it", () => {
    const on = disk();
    const one = opened(on);
    const two = opened(on);
    one.store.sendUserMessage("shared");
    const id = one.messages()[0].message_id as string;
    one.drop();
    two.drop();
    two.back();
    expect(two.again.map((m) => m.message_id)).toEqual([id]);
    two.apply({ type: "user_message_accepted", message_id: id });

    // Settled for both: the first has nothing left to send.
    one.back();
    expect(one.again).toEqual([]);
    turn(one, id, "shared");
    turn(two, id, "shared");
    one.replayDone();
    two.replayDone();
    expect([one.bubbles(), two.bubbles()]).toEqual([["shared"], ["shared"]]);
    expect(one.state.undelivered).toBe(false);
  });

  it("the same words from the other window are not taken for ours", () => {
    const p = opened();
    p.store.sendUserMessage("Continue");
    const id = p.messages()[0].message_id as string;
    turn(p, "from-the-phone", "Continue");
    p.drop();
    p.back();
    expect(p.again.map((m) => m.message_id)).toEqual([id]);
    turn(p, id, "Continue");
    expect(p.bubbles()).toEqual(["Continue", "Continue"]);
  });
});

it("works from memory where storage throws", () => {
  const broken = disk();
  broken.storage.setItem = () => {
    throw new Error("QuotaExceededError");
  };
  const p = opened(broken);
  p.store.sendUserMessage("still here");
  p.drop();
  p.back();
  expect(p.again).toEqual(p.messages());
});
