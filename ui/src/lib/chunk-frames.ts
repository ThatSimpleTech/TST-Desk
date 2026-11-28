// PERF-01 / PERF2-08: streamed chunks reach the transcript at most once a
// frame. Each assistant_delta re-rendered the whole reply (Markdown, syntax
// highlighting and sanitising of everything so far), so a long reply cost
// one full render per token: a 20,000-word reply froze the window for 15
// minutes, and reopening a chat stored as 5,541 chunks took 11. Chunks that
// arrive between two frames are joined into one event here first. A longer
// reply waits a little longer between renders, since each render costs more.

import type { DaemonEventUnion } from "./protocol";

type Chunk = Extract<DaemonEventUnion, { type: "assistant_delta" | "assistant_reasoning" }>;

/** Runs `flush` at the next opportunity, after at least `delayMs`. */
export type FrameScheduler = (flush: () => void, delayMs: number) => void;

/** A frame, or longer for a reply this long (characters). Capped so a huge
 *  reply still visibly moves. */
export function frameDelay(length: number): number {
  return Math.min(250, Math.floor(length / 2000));
}

function isChunk(event: DaemonEventUnion): event is Chunk {
  return event.type === "assistant_delta" || event.type === "assistant_reasoning";
}

function joins(held: Chunk, next: Chunk): boolean {
  return (
    held.type === next.type &&
    held.session_id === next.session_id &&
    (held.response_id ?? null) === (next.response_id ?? null)
  );
}

export interface ChunkFrames {
  /** Hold a chunk, or apply what is held and then this event. */
  push(event: DaemonEventUnion): void;
  /** Apply what is held now: before anything reads or changes the transcript. */
  flush(): void;
}

/** `apply` is the store's reducer; `length` says how long the reply now is. */
export function createChunkFrames(
  apply: (event: DaemonEventUnion) => void,
  schedule: FrameScheduler,
  length: () => number,
): ChunkFrames {
  let held: Chunk | null = null;
  let scheduled = false;

  function flush(): void {
    scheduled = false;
    if (held === null) return;
    const event = held;
    held = null;
    apply(event);
  }

  return {
    push(event: DaemonEventUnion): void {
      if (!isChunk(event)) {
        flush();
        apply(event);
        return;
      }
      if (held !== null && joins(held, event)) {
        held = { ...held, delta: held.delta + event.delta, seq: event.seq };
      } else {
        flush();
        held = { ...event };
      }
      if (!scheduled) {
        scheduled = true;
        schedule(flush, frameDelay(length()));
      }
    },
    flush,
  };
}

/** The window's scheduler: the next animation frame after the delay. */
export function animationFrames(flush: () => void, delayMs: number): void {
  const frame = () => requestAnimationFrame(() => flush());
  if (delayMs <= 0) frame();
  else setTimeout(frame, delayMs);
}
