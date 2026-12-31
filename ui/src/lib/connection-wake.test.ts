// TD-5568: the host says that the engine is there, and the window connects.

import { afterEach, expect, it, vi } from "vitest";

const host = vi.hoisted(() => ({
  info: null as { port: number; token: string } | null,
  tell: undefined as ((event: { payload: unknown }) => void) | undefined,
}));

vi.mock("@tauri-apps/api/core", () => ({
  invoke: async (name: string) => (name === "get_daemon_info" ? host.info : null),
}));
vi.mock("@tauri-apps/api/event", () => ({
  listen: async (name: string, handler: (event: { payload: unknown }) => void) => {
    if (name === "daemon-status") host.tell = handler;
    return () => {};
  },
}));

import { connect, disconnect } from "./connection-status.svelte";

afterEach(() => {
  disconnect();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("connects as soon as the host has the engine", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("window", { __TAURI_INTERNALS__: {} });
  const opened: string[] = [];
  vi.stubGlobal(
    "WebSocket",
    class {
      constructor(url: string) {
        opened.push(url);
      }
      close(): void {}
    },
  );
  await connect();
  await vi.dynamicImportSettled();
  await vi.advanceTimersByTimeAsync(1600); // tries at 0, 0.5 and 1.5 s: the next is at 3.5 s
  expect(opened).toEqual([]);

  host.info = { port: 4711, token: "t" };
  host.tell?.({ payload: { state: "connected", port: 4711, restart: 0 } });
  await vi.dynamicImportSettled();
  await vi.advanceTimersByTimeAsync(0);
  expect(opened).toEqual(["ws://127.0.0.1:4711"]);
});
