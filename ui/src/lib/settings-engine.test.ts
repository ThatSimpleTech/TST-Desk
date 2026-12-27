// @vitest-environment jsdom
//
// TD-5536: Settings > Engine let "Grok Build" be chosen on a computer without
// the program, and then every new chat failed. The choice is held until the
// program is found, with the install page and "Check again" beside it. Mounted
// for real; only the socket is faked.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
	handlers: new Set<(event: DaemonEventUnion) => void>(),
	sent: [] as ClientMessageUnion[],
	opened: [] as string[],
}));

vi.mock("./connection-status.svelte.js", () => {
	const listen = (handler: (event: DaemonEventUnion) => void) => {
		mocks.handlers.add(handler);
		return () => mocks.handlers.delete(handler);
	};
	return {
		onDaemonEvent: listen,
		onEvent: listen,
		ws: { state: "connected" },
		sendToDaemon: (msg: ClientMessageUnion) => (mocks.sent.push(msg), true),
	};
});
vi.mock("./external-link", () => ({
	openExternal: (url: string) => (mocks.opened.push(url), Promise.resolve(true)),
}));

import SettingsEngine from "./components/SettingsEngine.svelte";
import { settings } from "./settings.svelte.js";

let component: ReturnType<typeof mount> | null = null;

function open(engine: "native" | "grok", found: boolean): void {
	settings.engine = engine;
	settings.grokAvailable = found;
	component = mount(SettingsEngine, { target: document.body });
	flushSync();
}

function control(label: string): HTMLButtonElement | HTMLAnchorElement | undefined {
	return [...document.querySelectorAll<HTMLButtonElement | HTMLAnchorElement>("button, a")].find((el) =>
		el.textContent?.trim().startsWith(label),
	);
}
const choice = (label: string): HTMLButtonElement => control(label) as HTMLButtonElement;

/** The engine's answer, as the settings store and the page get it. */
function answer(found: boolean): void {
	settings.grokAvailable = found;
	for (const handler of [...mocks.handlers]) {
		handler({ type: "setup_state", seq: 1, grok_available: found } as unknown as DaemonEventUnion);
	}
	flushSync();
}

beforeEach(() => {
	mocks.handlers.clear();
	mocks.sent.length = 0;
	mocks.opened.length = 0;
	settings.savingEngine = false;
	settings.managed = null;
});

afterEach(() => {
	if (component !== null) unmount(component);
	component = null;
});

describe("choosing Grok Build without the program", () => {
	it("holds the choice, with the install page and Check again", () => {
		open("native", false);
		expect(choice("Grok Build").disabled).toBe(true);
		expect(choice("TST native").disabled).toBe(false);
		expect(document.body.textContent).toContain("Grok Build is not on this computer");
		control("Install Grok Build")!.click();
		expect(mocks.opened).toEqual(["https://docs.x.ai/build/overview"]);

		choice("Check again").click();
		flushSync();
		expect(mocks.sent).toEqual([{ type: "get_setup_state" }]);
		answer(false);
		expect(document.body.textContent).toContain("Still not found");
		expect(choice("Grok Build").disabled).toBe(true);

		choice("Check again").click();
		answer(true);
		expect(choice("Grok Build").disabled).toBe(false);
		expect(control("Check again")).toBeUndefined();
		expect(document.body.textContent).not.toContain("not on this computer");
	});

	it("keeps a choice made before the program went, so it can be seen and changed", () => {
		open("grok", false);
		expect(choice("Grok Build").disabled).toBe(false);
		expect(choice("Grok Build").getAttribute("aria-checked")).toBe("true");
		expect(document.body.textContent).toContain("Grok Build is not on this computer");
		choice("TST native").click();
		expect(mocks.sent).toEqual([{ type: "set_engine", kind: "native" }]);
	});
});
