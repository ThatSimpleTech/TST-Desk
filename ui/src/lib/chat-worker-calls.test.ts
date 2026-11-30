// @vitest-environment jsdom
//
// TD-5423: a child's tool calls relayed onto the parent's log are
// Activity's, nested under the delegate row. The chat shows the delegate
// call alone, as before, fed through the app's own store.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync } from "svelte";

const tauri = vi.hoisted(() => ({ invoke: vi.fn(async () => null) }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: tauri.invoke }));
vi.mock("./machines.svelte.js", () => ({ machineNameFor: () => null }));
const socket = vi.hoisted(() => ({ handlers: new Set<(event: unknown) => void>() }));
vi.mock("./connection-status.svelte.js", async (importOriginal) => {
  const real = await importOriginal<typeof import("./connection-status.svelte.js")>();
  return {
    ...real,
    onDaemonEvent: (handler: (event: unknown) => void) => {
      socket.handlers.add(handler);
      return () => socket.handlers.delete(handler);
    },
    onConnectionState: () => () => {},
    onResume: () => () => {},
    sendToDaemon: () => true,
    attachToSession: () => {},
    detachFromSession: () => {},
  };
});

import type { ChatMessage } from "./chat-store";
import { chat, initChat, teardownChat } from "./chat-store.svelte.js";
import type { DaemonEventUnion } from "./protocol";

const SID = "sess-worker";

function emit(event: DaemonEventUnion): void {
  for (const handler of [...socket.handlers]) handler(event);
  flushSync();
}

function bindTo(sessionId: string): void {
  emit({
    type: "session_list",
    seq: 1,
    sessions: [
      {
        session_id: sessionId,
        workspace_path: "/workspace",
        state: "idle",
        created_at: "2026-10-14T10:00:00Z",
        updated_at: "2026-10-14T10:00:00Z",
        event_count: 0,
        archived: false,
        starred: false,
      },
    ],
  } as DaemonEventUnion);
}

const userTurn = { type: "user_turn", seq: 18, session_id: SID, turn_id: "turn-1", content: "Delegate it" } as DaemonEventUnion;

function call(seq: number, id: string, name: string, worker: boolean): DaemonEventUnion {
  return {
    type: "tool_call",
    seq,
    session_id: SID,
    tool_call_id: id,
    name,
    arguments: {},
    decision_class: "A",
    ...(worker ? { worker_id: "run-a", parent_call_id: "call_d" } : {}),
  } as DaemonEventUnion;
}

function result(seq: number, id: string, output: string, worker: boolean): DaemonEventUnion {
  return {
    type: "tool_result",
    seq,
    session_id: SID,
    tool_call_id: id,
    status: "success",
    output,
    truncated: false,
    ...(worker ? { worker_id: "run-a", parent_call_id: "call_d" } : {}),
  } as DaemonEventUnion;
}

function assistantRow(): ChatMessage {
  const row = chat.messages.find((m) => m.role === "assistant");
  if (row === undefined) throw new Error("no assistant row");
  return row;
}

beforeEach(() => {
  initChat();
  bindTo(SID);
});

afterEach(() => {
  teardownChat();
});

describe("a child's relayed calls in the chat (TD-5423)", () => {
  it("leaves them out: the delegate call is the chat's only tool", () => {
    emit(userTurn);
    emit(call(19, "call_d", "delegate", false));
    emit(call(20, "call_d/c0", "fs_read", true));
    emit(result(21, "call_d/c0", "the file", true));
    emit(result(22, "call_d", "summary", false));
    const tools = assistantRow().tools ?? [];
    expect(tools.map((t) => t.name)).toEqual(["delegate"]);
    expect(tools[0].output).toBe("summary");
  });
});
