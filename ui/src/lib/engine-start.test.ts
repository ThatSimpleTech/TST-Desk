// @vitest-environment jsdom
//
// TD-5583: what the window says and offers when the engine on this computer
// is starting, silent, or does not stay up.

import { flushSync, mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type Status = { state: string; port: number | null; restart: number; shared?: boolean };

const host = vi.hoisted(() => ({
  said: null as Status | null,
  answer: null as Promise<void> | null,
  tell: undefined as ((event: { payload: unknown }) => void) | undefined,
  asked: [] as string[],
}));

vi.mock("@tauri-apps/api/core", () => ({
  invoke: async (name: string) => {
    host.asked.push(name);
    if (name === "get_daemon_info") return { port: 4711, token: "t" };
    if (name !== "daemon_status") return null;
    const said = host.said;
    await host.answer;
    return said;
  },
}));
vi.mock("@tauri-apps/api/event", () => ({
  listen: async (name: string, handler: (event: { payload: unknown }) => void) => {
    if (name === "daemon-status") host.tell = handler;
    return () => {};
  },
}));

import ConnectionBanner from "./ConnectionBanner.svelte";
import { connect, daemon, disconnect, ws } from "./connection-status.svelte";

class Socket {
  static last: Socket | null = null;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  constructor() {
    Socket.last = this;
  }
  send(): void {}
  close(): void {}
  hear(message: object): void {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
}

let app: ReturnType<typeof mount> | null = null;

const tell = (state: string, restart = 0): void => {
  host.tell?.({ payload: { state, port: state === "connected" ? 4711 : null, restart } });
  flushSync();
};
const label = (): string => document.querySelector(".status")!.textContent!.trim();
const button = (): HTMLButtonElement | null => document.querySelector("button");

/** Time passes, with or without the engine's ping every 15 s. */
async function pass(seconds: number, pings = false): Promise<void> {
  for (let t = 0; t < seconds; t += 5) {
    await vi.advanceTimersByTimeAsync(5_000);
    if (pings && (t + 5) % 15 === 0) Socket.last?.hear({ type: "ping" });
  }
  flushSync();
}

async function open(): Promise<void> {
  void connect();
  await vi.dynamicImportSettled();
  await vi.advanceTimersByTimeAsync(0);
  flushSync();
}

/** The window has the engine: the socket is open and greeted. */
async function connected(): Promise<void> {
  await open();
  tell("connected");
  await vi.advanceTimersByTimeAsync(0);
  Socket.last!.onopen?.();
  Socket.last!.hear({ type: "hello_ack", version: 1, seq: 0 });
  flushSync();
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("WebSocket", Socket);
  Object.assign(window, { __TAURI_INTERNALS__: {} });
  Object.assign(host, { said: null, answer: null, asked: [] });
  app = mount(ConnectionBanner, { target: document.body });
  flushSync();
});

afterEach(async () => {
  disconnect();
  Object.assign(daemon, { state: "starting", port: null, restart: 0 });
  ws.state = "disconnected";
  if (app !== null) await unmount(app);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("what the host said before the window listened (EN-83)", () => {
  it("does not begin with a failed start", () => {
    expect(label()).not.toContain("Couldn’t start");
  });

  it("asks the host and takes its answer", async () => {
    host.said = { state: "crashed", port: null, restart: 5 };
    await open();
    expect(daemon).toMatchObject({ state: "crashed", restart: 5 });
  });

  it("keeps newer news than the answer", async () => {
    let answered = (): void => {};
    host.answer = new Promise((resolve) => (answered = resolve));
    host.said = { state: "crashed", port: null, restart: 5 };
    await open();
    tell("connected");
    answered();
    await vi.advanceTimersByTimeAsync(0);
    expect(daemon).toMatchObject({ state: "connected", restart: 0 });
  });
});

describe("an engine that does not stay up (EN-89, u-three-restarts)", () => {
  it("says so, and offers a start once the host waits longer", async () => {
    await open();
    tell("crashed", 1);
    expect(label()).toBe("Daemon crashed — reconnecting");
    expect(button()).toBeNull();
    tell("crashed", 4);
    expect(label()).toBe("The engine isn’t running. Trying again…");
    expect(button()?.textContent).toBe("Start the engine again");
    button()!.click();
    await vi.dynamicImportSettled();
    expect(host.asked).toContain("start_engine_again");
    // A start is under way: still said, nothing to press.
    tell("starting", 4);
    expect(label()).toBe("The engine isn’t running. Trying again…");
    expect(button()).toBeNull();
    tell("starting", 0);
    expect(label()).toBe("Connecting…");
  });
});

describe("an engine that runs and says nothing (EN-88)", () => {
  it("offers a start after a minute, and starts nothing by itself", async () => {
    await connected();
    await pass(300, true);
    expect(label()).toBe("Connected");
    expect(button()).toBeNull();
    await pass(50);
    expect(label()).toBe("Connected");
    await pass(15);
    expect(label()).toBe("The engine isn’t answering");
    expect(button()?.textContent).toBe("Start the engine again");
    expect(host.asked).not.toContain("start_engine_again");
    button()!.click();
    await vi.dynamicImportSettled();
    expect(host.asked).toContain("start_engine_again");
  });

  it("has no button for the engine of another TST Desk, and says whose it is (TD-5605)", async () => {
    await connected();
    host.tell!({ payload: { state: "connected", port: 4711, restart: 0, shared: true } });
    await pass(65);
    expect(label()).toBe("The other TST Desk’s engine isn’t answering");
    expect(document.querySelector("[title]")!.getAttribute("title")).toContain("Start it again in the one opened first");
    expect(button()).toBeNull();
    // That one was closed, and this window has an engine of its own.
    tell("connected");
    await pass(65);
    expect(label()).toBe("The engine isn’t answering");
    expect(button()?.textContent).toBe("Start the engine again");
  });

  it("takes it back when the engine is heard again", async () => {
    await connected();
    await pass(65);
    expect(button()).not.toBeNull();
    Socket.last!.hear({ type: "ping" });
    await pass(5);
    expect(label()).toBe("Connected");
    expect(button()).toBeNull();
  });

  it("does not take a computer that slept for a silent engine", async () => {
    await connected();
    await pass(30, true);
    vi.setSystemTime(Date.now() + 8 * 3600_000);
    await pass(10);
    expect(label()).toBe("Connected");
  });

  it("notices an engine that never greets the window", async () => {
    await open();
    tell("connected");
    await pass(65);
    expect(label()).toBe("The engine isn’t answering");
    expect(button()).not.toBeNull();
  });
});
