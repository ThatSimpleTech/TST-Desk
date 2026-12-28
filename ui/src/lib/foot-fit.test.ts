// @vitest-environment jsdom
//
// The foot of Modern's window on a phone is one row (TD-5567): what gives way
// when it gets narrow, in which order, and that a number never does. jsdom
// draws nothing, so the widths here are made up; the real ones are measured in
// a browser (e2e/phone.spec.ts).

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

vi.mock("./connection-status.svelte.js", async (original) => ({
	...(await original<Record<string, unknown>>()),
	sendToDaemon: () => true,
	ws: { state: "connected" },
}));

import FootLine from "./components/FootLine.svelte";
import { cuKill } from "./cu-kill.svelte.js";
import { FOOT_STEPS, fitFoot, footState, footSteps } from "./foot-fit";
import { narrowMediaQuery } from "./layout-mode";
import { setLook } from "./looks/store.svelte.js";
import { resetSession, session } from "./session-status.svelte.js";
import { settings } from "./settings.svelte.js";

const LETTER = 6;
let app: ReturnType<typeof mount> | null = null;
let room = 0;
let phone = true;
let resized: (() => void)[] = [];
let watching = 0;

const part = (name: string): HTMLElement => document.querySelector<HTMLElement>(`[data-part~="${name}"]`)!;
const has = (step: string): boolean => (part("foot").dataset.state ?? "").split(" ").includes(step);

/** The bar is there when the context is nearly full, until it gives way. */
const barred = (): boolean => !has("no-bar") && /near|over/.test(part("context-gauge").dataset.state ?? "");

/** What the rules in looks/modern.css leave on the screen, at six pixels a letter. */
function factsWidth(): number {
	const words = (name: string): number => {
		const text = document.querySelector(`[data-part~="${name}"]`)?.textContent ?? "";
		return text.trim().length * LETTER;
	};
	const context = words("context-number") - (has("no-window") ? words("context-window") : 0) + (barred() ? 48 : 0);
	const stop = has("no-word") ? 44 : words("screen-stop") + 18;
	return context + words("cost-button") + stop;
}

beforeEach(() => {
	resized = [];
	watching = 0;
	phone = true;
	vi.stubGlobal("ResizeObserver", class {
		constructor(run: () => void) { resized.push(run); watching += 1; }
		observe(): void {}
		unobserve(): void {}
		disconnect(): void { watching -= 1; }
	});
	vi.stubGlobal("matchMedia", (media: string) => ({
		media,
		get matches() { return phone && media === narrowMediaQuery(); },
		addEventListener: () => {},
		removeEventListener: () => {},
	}));
	vi.stubGlobal("requestAnimationFrame", (run: () => void) => (run(), 1));
	vi.stubGlobal("cancelAnimationFrame", () => {});
	vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
		const name = (this.dataset.part ?? "").split(" ")[0];
		const width = name === "facts" ? factsWidth()
			: name === "workspace-button" ? (this.textContent ?? "").trim().length * LETTER + 28
			: name === "context-bar" && barred() ? 40 : 0;
		return { width, height: 0, x: 0, y: 0, top: 0, left: 0, right: width, bottom: 0 } as DOMRect;
	});
	vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => room);
	const real = window.getComputedStyle.bind(window);
	vi.stubGlobal("getComputedStyle", (el: Element) => {
		const style = real(el);
		return new Proxy(style, { get: (from, key) => (key === "fontSize" ? "12px" : Reflect.get(from, key)) });
	});
	setLook("modern");
	Object.assign(session, { sessionId: "s1", workspacePath: "/home/sam/orchard-map-second-planting" });
	session.context = { tier: "brain", used_tokens: 184_000, context_window: 262_144, compact_at: 209_715, model: "acme/atlas", fallback: 0 };
	session.cost.session = 2.22;
	session.cost.unpriced = 3;
	settings.cuEnabled = true;
	cuKill.killed = true;
});

afterEach(() => {
	if (app !== null) void unmount(app);
	app = null;
	document.body.replaceChildren();
	resetSession();
	cuKill.killed = false;
	cuKill.reason = null;
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

function render(width: number): void {
	room = width;
	app = mount(FootLine, { target: document.body, props: { pickDirectory: async () => null } });
	flushSync();
}

function resize(width: number): string {
	room = width;
	for (const run of resized) run();
	return part("foot").dataset.state ?? "";
}

describe("the order in which things give way", () => {
	it("is the bar, the folder's name, the window's size, Done, the word of Stop computer use, then other words", () => {
		expect(FOOT_STEPS).toEqual(["no-bar", "short-folder", "no-window", "no-done", "no-word", "short-words", "two-rows"]);
		expect(footState(0)).toBe("");
		expect(footState(3)).toBe("no-bar short-folder no-window");
	});

	it("takes the first state that fits, and a second row only when none does", () => {
		expect(footSteps(() => true)).toBe(0);
		expect(footSteps((taken) => taken >= 4)).toBe(4);
		expect(footSteps(() => false)).toBe(FOOT_STEPS.length);
		expect(footState(FOOT_STEPS.length)).toBe("no-bar short-folder no-window no-word two-rows");
	});
});

describe("the line on a phone", () => {
	it("gives way step by step as it gets narrower, and takes it all back", () => {
		render(900);
		expect(part("foot").dataset.state).toBe("");
		const seen = [900, 500, 420, 320, 300, 200].map(resize);
		expect(seen).toEqual([
			"",
			"no-bar",
			"no-bar short-folder",
			"no-bar short-folder",
			"no-bar short-folder no-window",
			"no-bar short-folder no-window no-done no-word",
		]);
		expect(resize(900)).toBe("");
	});

	it("looks again when a word changes that is out of sight", async () => {
		render(300);
		expect(has("no-window")).toBe(true);
		session.context = { ...session.context!, used_tokens: 1_000, context_window: 1_000_000 };
		cuKill.killed = false;
		session.cost.unpriced = 0;
		session.workspacePath = "/home/sam/barn";
		flushSync();
		await Promise.resolve();
		expect(part("foot").dataset.state).toBe("");
	});

	it("leaves a wide window alone", () => {
		phone = false;
		render(200);
		expect(part("foot").dataset.state).toBeUndefined();
	});

	it("never takes the numbers or the sign, and a reader hears all of it at every step", () => {
		render(200);
		expect(part("cost-button").textContent?.trim()).toBe("$2.22+");
		expect(part("context-number").textContent).toBe("184k / 256k");
		expect(part("context-window").textContent).toBe(" / 256k");
		expect(part("context-button").getAttribute("aria-label")).toBe("184k / 256k");
		expect(part("screen-stop").getAttribute("aria-label")).toBe("Resume computer use");
		expect(part("screen-stop").querySelector("svg")).not.toBeNull();
		expect(part("screen-stop-word").textContent).toBe("Computer use stopped");
	});

	it("is measured before it is drawn when the phone is turned, and by nobody once it is gone", () => {
		const removed = vi.spyOn(MutationObserver.prototype, "disconnect");
		render(900);
		room = 240;
		window.dispatchEvent(new Event("resize"));
		expect(has("no-window")).toBe(true);
		const foot = part("foot");
		expect(watching).toBe(1);
		void unmount(app!);
		app = null;
		expect(watching).toBe(0);
		expect(removed).toHaveBeenCalled();
		room = 900;
		window.dispatchEvent(new Event("resize"));
		expect(foot.dataset.state).toContain("no-window");
	});

	it("says that computer use paused by itself, where the sentence has no room", () => {
		cuKill.reason = "paused";
		render(200);
		expect(part("screen-stop-word").textContent).toBe("Computer use paused");
		expect(part("screen-stop-reason").textContent).toBe("Paused: you used the mouse or keyboard");
		void unmount(app!);
		phone = false;
		render(900);
		expect(part("screen-stop-word").textContent).toBe("Computer use stopped");
	});

	it("does nothing to a line without its two halves", () => {
		const empty = document.createElement("div");
		fitFoot(empty);
		expect(empty.dataset.state).toBeUndefined();
	});
});
