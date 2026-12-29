// @vitest-environment jsdom
//
// The undo in the chat itself (TD-5585): a finished restore stands there with
// its own Undo, and where commands can't be undone the chat says so once.

import { afterEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const sent = vi.hoisted(() => [] as Record<string, unknown>[]);
vi.mock("./connection-status.svelte.js", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  sendToDaemon: (msg: Record<string, unknown>) => {
    sent.push(msg);
    return true;
  },
}));

import MessageBubble from "./components/chat/MessageBubble.svelte";
import TimelineEntryRow from "./components/TimelineEntryRow.svelte";
import { chat } from "./chat-store.svelte.js";
import { createChatState, createChatStore, type ChatDeps, type ChatState } from "./chat-store";
import type { DaemonEventUnion } from "./protocol";
import fixtures from "./protocol-fixtures.json";
import { closeRestore } from "./rewind-store.svelte.js";
import { eventToEntry } from "./timeline";

const RESTORED = fixtures.files_restored_undo as DaemonEventUnion & { type: "files_restored" };
const SLOW = "This folder takes too long to look through after every command.";

function chatAfter(...events: DaemonEventUnion[]): ChatState {
  const deps: ChatDeps = { send: () => true, attach: () => {}, detach: () => {} };
  const state = createChatState();
  const store = createChatStore(deps, state);
  store.applyEvent({
    type: "session_list",
    seq: 1,
    sessions: [{ session_id: "sess-1", workspace_path: "/w", tier: "brain", state: "running" }],
  } as unknown as DaemonEventUnion);
  for (const event of events) store.applyEvent(event);
  return state;
}

const turn = { type: "user_turn", session_id: "sess-1", seq: 2, turn_id: "turn-1", content: "go" } as DaemonEventUnion;
let view: ReturnType<typeof mount> | null = null;

afterEach(() => {
  closeRestore();
  if (view) void unmount(view);
  view = null;
  document.body.innerHTML = "";
  sent.length = 0;
});

describe("a restore in the chat", () => {
  it("stands there with its own Undo, until that is used", () => {
    const state = chatAfter(turn, RESTORED);
    const row = state.messages.at(-1)!;
    expect(row).toMatchObject({ role: "notice", undo: { turnId: "turn-1", seq: 9, gitState: [""] } });
    expect(row.text).toMatch(/^Files restored to an earlier message\. Put back 2 files, removed 1 file/);

    const after = chatAfter(turn, RESTORED, { ...RESTORED, seq: 12, undoes: 9 });
    expect(after.messages.slice(-2).map((m) => m.undo?.seq)).toEqual([undefined, 12]);
    expect(after.messages.at(-1)!.text).toMatch(/^The restore was undone\./);
  });

  it("has no Undo when the engine kept nothing for it", () => {
    const state = chatAfter(turn, { ...RESTORED, undo_point: null });
    expect(state.messages.at(-1)!.undo).toBeUndefined();
  });

  it("asks what the undo would change", () => {
    chat.sessionId = "sess-1";
    const message = chatAfter(turn, RESTORED).messages.at(-1)!;
    view = mount(MessageBubble, { target: document.body, props: { message } });
    flushSync();
    document.querySelector<HTMLButtonElement>('[data-part~="chat-notice-undo"]')!.click();
    expect(sent).toEqual([fixtures.preview_restore_files_undo]);
  });

  it("can be undone from the activity too, where an edited message took its line away", () => {
    chat.sessionId = "sess-1";
    const entry = eventToEntry(RESTORED)!;
    view = mount(TimelineEntryRow, { target: document.body, props: { entry, expanded: true, ontoggle: () => {} } });
    flushSync();
    document.querySelector<HTMLButtonElement>('[data-part~="activity-entry-undo"]')!.click();
    expect(sent).toEqual([fixtures.preview_restore_files_undo]);
  });
});

it("keeps a line where commands can't be undone, and none for a passing notice", () => {
  const notice = (code: string, message: string) =>
    ({ type: "checkpoint_notice", session_id: "sess-1", seq: 3, code, message }) as DaemonEventUnion;
  const state = chatAfter(turn, notice("undo_slow", SLOW), notice("no_git", "Not a git repository."));
  expect(state.messages.at(-1)!.parts).toEqual([{ kind: "moved", line: SLOW }]);
});
