// An engine that runs but says nothing (TD-5583, EN-88). It pings every 15 s,
// and the host only sees whether its process lives. The banner says so and
// offers to start it again; nothing is started again by itself.

import type { DaemonStatus } from "./connection-status.svelte.js";

/** Four pings missed. */
export const ENGINE_QUIET_AFTER_MS = 60_000;
const TICK_MS = 5_000;

export const engine = $state<{ quiet: boolean }>({ quiet: false });

export class EngineWatch {
  private timer: ReturnType<typeof setInterval> | null = null;
  private connected = false;
  private since = 0;
  private lastTick = 0;

  /** `heardAt` is when the last frame came, in epoch ms. */
  constructor(private readonly heardAt: () => number) {}

  /** The host said something about the engine: the wait begins anew. */
  told(state: DaemonStatus["state"]): void {
    this.connected = state === "connected";
    this.since = this.lastTick = Date.now();
    engine.quiet = false;
    this.timer ??= setInterval(() => this.look(), TICK_MS);
  }

  private look(): void {
    const now = Date.now();
    // The computer slept or this page did: the engine gets its time again.
    if (now - this.lastTick > 3 * TICK_MS) this.since = now;
    this.lastTick = now;
    const last = Math.max(this.since, this.heardAt());
    engine.quiet = this.connected && now - last >= ENGINE_QUIET_AFTER_MS;
  }

  stop(): void {
    if (this.timer !== null) clearInterval(this.timer);
    this.timer = null;
    engine.quiet = false;
  }
}

/** The banner's button. The host stops a running engine first. */
export async function startEngineAgain(): Promise<void> {
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke("start_engine_again");
}
