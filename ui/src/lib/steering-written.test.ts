// @vitest-environment jsdom
//
// A skill, helper, command or memory file the agent wrote loads in later chats
// of the project: the chat says so where it happened (TD-5579).

import { afterEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const opened = vi.hoisted(() => ({ paths: [] as string[], tauri: true }));
vi.mock("./open-file", () => ({
  isTauri: () => opened.tauri,
  openSessionPath: async (_session: string, path: string) => {
    opened.paths.push(path);
    return true;
  },
}));
vi.mock("./connection-status.svelte.js", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  sendToDaemon: () => true,
}));

import MessageBubble from "./components/chat/MessageBubble.svelte";
import type { ChatMessage } from "./chat-message";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import type { DaemonEventUnion } from "./protocol";

const SKILL = ".tst/skills/deploy/SKILL.md";
let seq = 1;
const ev = (event: Record<string, unknown>): DaemonEventUnion =>
  ({ session_id: "s1", seq: ++seq, ...event }) as DaemonEventUnion;

function replyAfter(...events: DaemonEventUnion[]): ChatMessage {
  const deps: ChatDeps = { send: () => true, attach: () => {}, detach: () => {} };
  const state = createChatState();
  const store = createChatStore(deps, state);
  store.applyEvent({
    type: "session_list",
    seq: 1,
    sessions: [{ session_id: "s1", workspace_path: "/w", tier: "brain", state: "running" }],
  } as unknown as DaemonEventUnion);
  store.applyEvent(ev({ type: "user_turn", turn_id: "t1", content: "go" }));
  for (const event of events) store.applyEvent(event);
  return state.messages.filter((message) => message.role === "assistant").at(-1) as ChatMessage;
}

const wrote = (extra: Record<string, unknown> = {}): DaemonEventUnion =>
  ev({
    type: "steering_written",
    workspace_path: "/w",
    files: [{ path: SKILL, kind: "skill", new: true }],
    more: 0,
    ...extra,
  });

let view: ReturnType<typeof mount> | null = null;
function line(message: ChatMessage): HTMLElement | null {
  view = mount(MessageBubble, { target: document.body, props: { message } });
  flushSync();
  return document.querySelector('[data-part="steering-written"]');
}

afterEach(() => {
  if (view) void unmount(view);
  view = null;
  document.body.innerHTML = "";
  opened.paths = [];
  opened.tauri = true;
});

describe("a file that steers later chats", () => {
  it("is named in the reply, and opens from there", () => {
    const row = line(replyAfter(wrote()));
    expect(row?.textContent?.replace(/\s+/g, " ").trim()).toBe(
      `This text will steer later chats in this project: ${SKILL}`,
    );
    row?.querySelector("button")?.click();
    expect(opened.paths).toEqual([`/w/${SKILL}`]);
  });

  it("counts the files past the ones it names", () => {
    expect(line(replyAfter(wrote({ more: 3 })))?.textContent).toContain("and 3 more");
  });

  it("is plain text where a file cannot be opened", () => {
    opened.tauri = false;
    const row = line(replyAfter(wrote()));
    expect(row?.querySelector("button")).toBeNull();
    expect(row?.textContent).toContain(SKILL);
  });

  it("stays out of another chat", () => {
    const message = replyAfter(ev({ type: "assistant_delta", delta: "Hi", response_id: "r1" }), wrote({ session_id: "s2" }));
    expect(line(message)).toBeNull();
  });
});
