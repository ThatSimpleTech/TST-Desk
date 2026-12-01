// The ready signal (TD-5427): tells the host this window drew.
//
// A web view that cannot draw says nothing at all, so the host takes silence
// as failure and relaunches the app without compositing
// (shell/src/webview_watch). The first animation-frame callback runs before
// its frame is drawn; the second runs only once a frame has been.

import { isTauri } from "./open-file";

export interface PaintDeps {
	inTauri?: () => boolean;
	frame?: (callback: () => void) => void;
	invoke?: (command: string) => Promise<unknown>;
}

let asked = false;

/** Reset for tests. */
export function resetPaintSignal(): void {
	asked = false;
}

async function send(invoke: PaintDeps["invoke"]): Promise<void> {
	try {
		const call = invoke ?? (await import("@tauri-apps/api/core")).invoke;
		await call("ui_painted");
	} catch (error) {
		console.error("the host did not take the ready signal", error);
	}
}

/** Signal the host after the first drawn frame. Once per window; a browser
    attach has no host to tell. */
export function signalPainted(deps: PaintDeps = {}): void {
	if (asked || !(deps.inTauri ?? isTauri)()) return;
	asked = true;
	const frame = deps.frame ?? ((callback: () => void) => requestAnimationFrame(callback));
	frame(() => frame(() => void send(deps.invoke)));
}
