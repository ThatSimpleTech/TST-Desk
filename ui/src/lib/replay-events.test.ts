// A replay that comes many events to a message (TD-5578): the window ends up
// with what it had when each event came by itself.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProtocolClient, type SocketLike } from "./client";
import type { DaemonEventUnion } from "./protocol";

const CHAT = "s1";

interface Logged {
  type: string;
  seq: number;
  session_id: string;
  delta?: string;
  response_id?: string;
}

class FakeSocket implements SocketLike {
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  sent: Record<string, unknown>[] = [];
  closed = false;
  send(data: string): void {
    this.sent.push(JSON.parse(data) as Record<string, unknown>);
  }
  close(): void {
    this.closed = true;
    this.onclose?.();
  }
  gets(message: unknown): void {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
}

/** A client on a fake line, connected; what its stores were given. */
async function connected() {
  const sockets: FakeSocket[] = [];
  const got: Logged[] = [];
  const client = new ProtocolClient(
    {
      getDaemonInfo: async () => ({ port: 1, token: "t" }),
      socketFactory: () => {
        const socket = new FakeSocket();
        sockets.push(socket);
        return socket;
      },
    },
    { onEvent: (event: DaemonEventUnion) => void got.push(event as unknown as Logged) },
  );
  const greet = async (): Promise<FakeSocket> => {
    await vi.advanceTimersByTimeAsync(1000);
    const socket = sockets.at(-1)!;
    socket.onopen?.();
    socket.gets({ type: "hello_ack", version: 1 });
    return socket;
  };
  void client.start();
  const socket = await greet();
  return { client, got, socket, greet };
}

function piece(seq: number, delta: string, response_id = "r1", type = "assistant_delta"): Logged {
  return { type, seq, session_id: CHAT, delta, response_id };
}

/** One `replay_events`, with the events as given. */
function part(first_seq: number, events: Logged[]) {
  return { type: "replay_events", session_id: CHAT, first_seq, seq: events.at(-1)!.seq, events };
}

/** What the engine sends for `events`: the pieces of a text in one, `size` numbers to a message. */
function parts(events: Logged[], size: number, known: number | null) {
  const found = [];
  for (let at = 0; at < events.length; at += size) {
    const joined: Logged[] = [];
    for (const event of events.slice(at, at + size)) {
      const last = joined.at(-1);
      if (last && last.delta !== undefined && last.type === event.type && last.response_id === event.response_id && last.seq !== known) {
        last.delta += event.delta;
        last.seq = event.seq;
      } else joined.push({ ...event });
    }
    found.push(part(events[at].seq, joined));
  }
  return found;
}

/** The events as a window shows them: a text is one, whatever pieces it came in. */
function shown(events: Logged[]): string[] {
  const told: [string, string][] = [];
  for (const event of events) {
    const which = event.delta === undefined ? `${event.type} ${event.seq}` : `${event.type} ${event.response_id}`;
    if (event.delta !== undefined && told.at(-1)?.[0] === which) told.at(-1)![1] += event.delta;
    else told.push([which, event.delta ?? ""]);
  }
  return told.map(([which, text]) => `${which}: ${text}`);
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(console, "warn").mockImplementation(() => {});
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("a replay in replay_events", () => {
  it("hands on each event in it, in order, and goes on after the last", async () => {
    const { client, got, socket } = await connected();
    client.attach(CHAT);
    socket.gets(part(1, [{ type: "user_turn", seq: 1, session_id: CHAT }, piece(40, "Hello")]));
    socket.gets(part(41, [piece(90, " there")]));
    socket.gets(piece(91, "."));
    expect(got.map((event) => event.seq)).toEqual([1, 40, 90, 91]);
    expect(shown(got)).toEqual(["user_turn 1: ", "assistant_delta r1: Hello there."]);
    expect(client.lastSeq(CHAT)).toBe(91);
    expect(socket.closed).toBe(false);
  });

  it("asks again from where it stands when something is missing, and takes nothing after it", async () => {
    const { client, got, socket, greet } = await connected();
    client.attach(CHAT);
    socket.gets(part(1, [piece(10, "a")]));
    socket.gets(part(12, [piece(20, "c"), piece(30, "d", "r2")]));
    expect(shown(got)).toEqual(["assistant_delta r1: a"]);
    expect(socket.closed).toBe(true);
    const next = await greet();
    expect(next.sent.at(-1)).toEqual({ type: "attach", session_id: CHAT, from_seq: 11 });
  });

  it("does not take a text of which it has a part already", async () => {
    const { client, got, socket, greet } = await connected();
    client.attach(CHAT);
    socket.gets(part(1, [piece(10, "a")]));
    socket.gets(part(5, [piece(20, "ab")]));
    expect(shown(got)).toEqual(["assistant_delta r1: a"]);
    expect((await greet()).sent.at(-1)).toMatchObject({ type: "attach", from_seq: 11 });
  });

  it("goes past an event it does not know", async () => {
    const { client, got, socket } = await connected();
    client.attach(CHAT);
    socket.gets(part(1, [{ type: "assistant_glow", seq: 1, session_id: CHAT }, piece(2, "a")]));
    expect(got.map((event) => event.type)).toEqual(["assistant_delta"]);
    expect(client.unknownEventCount).toBe(1);
  });

  it("drops the rest of a replay it let go, and takes the new one", async () => {
    const { client, got, socket } = await connected();
    client.attach(CHAT);
    socket.gets(part(1, [piece(10, "a")]));
    client.detach(CHAT);
    socket.gets(part(11, [piece(20, "b")]));
    client.attach(CHAT);
    socket.gets(part(21, [piece(30, "c")]));
    got.length = 0;
    socket.gets(part(1, [piece(20, "ab")]));
    socket.gets(part(21, [piece(30, "c")]));
    expect(shown(got)).toEqual(["assistant_delta r1: abc"]);
    expect(socket.closed).toBe(false);
  });

  it("shows the same whatever is cut off, left and opened again on the way", async () => {
    for (let seed = 1; seed <= 60; seed++) {
      let state = seed * 7919;
      const chance = (below: number): number => (state = (state * 48271) % 2147483647) % below;
      const log: Logged[] = [];
      while (log.length < 120) {
        const type = ["assistant_delta", "assistant_reasoning", "cost_update"][chance(3)];
        const answer = `r${chance(3)}`;
        for (let n = chance(12); n >= 0; n--) {
          const seq = log.length + 1;
          log.push(type === "cost_update" ? { type, seq, session_id: CHAT } : piece(seq, `${seq} `, answer, type));
        }
      }
      const line = await connected();
      let { socket } = line;
      let known: number | null = null; // the last number this line was sent
      let written = 40; // what the log has so far
      const opens = (): unknown[] => {
        const from = socket.sent.at(-1)!.from_seq as number;
        const sent = parts(log.slice(from - 1, written), 1 + chance(40), known);
        known = Math.max(known ?? 0, written);
        return sent;
      };
      line.client.attach(CHAT);
      let coming = opens();
      for (let step = 0; step < 25; step++) {
        for (let n = chance(6); n > 0 && coming.length > 0; n--) socket.gets(coming.shift());
        const what = chance(4);
        if (what === 0) {
          // The line is lost; the window comes back for the rest.
          socket.onclose?.();
          socket = await line.greet();
          known = null;
          coming = opens();
        } else if (what === 1) {
          // The person looks at another chat and comes back; the old replay still arrives first.
          line.client.detach(CHAT);
          line.got.length = 0;
          line.client.attach(CHAT);
          coming.push(...opens());
        } else if (what === 2 && written < log.length) {
          coming.push(log[written]);
          written += 1;
          known = written;
        }
      }
      for (const message of coming) socket.gets(message);
      expect(shown(line.got), `seed ${seed}`).toEqual(shown(log.slice(0, written)));
      expect(line.client.lastSeq(CHAT)).toBe(written);
      expect(socket.closed).toBe(false);
      line.client.stop();
    }
  });
});
