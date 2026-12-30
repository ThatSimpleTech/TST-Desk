// @vitest-environment jsdom
//
// TD-5592: the switch "Run commands in a closed-off space" with its websites, in the
// real Settings, and the way to a server that runs in there.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion, SetupState } from "./protocol";

const mocks = vi.hoisted(() => ({
	handlers: new Set<(e: DaemonEventUnion) => void>(),
	sent: [] as ClientMessageUnion[],
	connected: true,
	tauri: true,
}));

vi.mock("./connection-status.svelte.js", async (original) => ({
	...(await original<Record<string, unknown>>()),
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handlers.add(handler);
		return () => mocks.handlers.delete(handler);
	},
	sendToDaemon: (msg: ClientMessageUnion) => {
		if (mocks.connected) mocks.sent.push(msg);
		return mocks.connected;
	},
}));
vi.mock("./open-file", async (original) => ({
	...(await original<Record<string, unknown>>()),
	isTauri: () => mocks.tauri,
}));

import ClosedSpaceSettings from "./components/ClosedSpaceSettings.svelte";
import { resetSettings, startSettings } from "./settings.svelte.js";
import { reachable } from "./space-server";
import { websiteNames } from "./website-names";

let app: ReturnType<typeof mount>;
let stop: () => void = () => {};

function push(event: Record<string, unknown>): void {
	for (const handler of mocks.handlers) handler(event as unknown as DaemonEventUnion);
	flushSync();
}

function state(on: boolean, websites = ["pypi.org"], more: Partial<SetupState> = {}): void {
	push({ type: "setup_state", presets: [], closed_space: on, closed_space_websites: websites, ...more });
}

const refuse = (message: string, kind = "set_closed_space"): void =>
	push({ type: "error", seq: 0, code: "bad_request", message, in_reply_to: kind });
const toggle = (): HTMLButtonElement => document.querySelector<HTMLButtonElement>("[role=switch]")!;
const list = (): HTMLTextAreaElement => document.querySelector("textarea")!;
const button = (label: string): HTMLButtonElement | undefined =>
	[...document.querySelectorAll("button")].find((b) => b.textContent?.trim() === label);
const told = (element: Element): string =>
	element
		.getAttribute("aria-describedby")!
		.split(" ")
		.map((id) => document.getElementById(id)?.textContent?.replace(/\s+/g, " ").trim())
		.join(" ");

function type(text: string): void {
	list().value = text;
	list().dispatchEvent(new Event("input", { bubbles: true }));
	flushSync();
}

beforeEach(() => {
	mocks.connected = mocks.tauri = true;
	mocks.sent = [];
	resetSettings();
	stop = startSettings();
	mocks.sent = [];
	app = mount(ClosedSpaceSettings, { target: document.body });
	flushSync();
});

afterEach(() => {
	void unmount(app);
	stop();
	resetSettings();
	document.body.replaceChildren();
	vi.useRealTimers();
});

describe("the switch", () => {
	it("is off, says what it does, and turns on and off", () => {
		state(false);
		expect(toggle().getAttribute("aria-checked")).toBe("false");
		expect(told(toggle())).toContain("no longer ask");
		expect(told(toggle())).toContain("another website, another folder, docker, git push");
		expect(told(toggle())).toContain("While a program is still running inside");
		expect(document.querySelector("textarea")).toBeNull();
		toggle().click();
		expect(mocks.sent).toEqual([{ type: "set_closed_space", enabled: true }]);
		state(true);
		expect(toggle().getAttribute("aria-checked")).toBe("true");
		expect(list().value).toBe("pypi.org");
		toggle().click();
		expect(mocks.sent.at(-1)).toEqual({ type: "set_closed_space", enabled: false });
	});

	it("is grey with the engine's reason where it can't work, and can still be turned off", () => {
		const why = "Not possible on this computer: bubblewrap is not installed.";
		state(false, [], { closed_space_missing: why });
		expect(toggle().disabled).toBe(true);
		expect(told(toggle())).toContain(why);
		state(true, [], { closed_space_missing: why });
		expect(toggle().disabled).toBe(false);
	});

	it("says beside itself why it could not be turned on", () => {
		state(false);
		toggle().click();
		refuse("Not possible on this computer: no answer.");
		expect(told(toggle())).toContain("Not possible on this computer: no answer.");
		toggle().click();
		state(true);
		expect(told(toggle())).not.toContain("no answer");
	});

	it("is grey where the organisation decides", () => {
		state(false, [], { managed: { state: "active", path: "/etc/p.yaml", locked_keys: ["sandbox"] } as never });
		expect(toggle().disabled).toBe(true);
		expect(document.body.textContent).toContain("Managed by your organisation (/etc/p.yaml).");
	});
});

describe("the list of websites", () => {
	it("is saved as names, and what is typed stays until it is", () => {
		state(true);
		expect(button("Save the list")).toBeUndefined();
		type("pypi.org\nhttps://Registry.npmjs.org/left-pad\n");
		button("Save the list")!.click();
		expect(mocks.sent).toEqual([{ type: "set_closed_space", websites: ["pypi.org", "registry.npmjs.org"] }]);
		// Something else in the settings changes meanwhile.
		state(true);
		expect(list().value).toContain("https://Registry");
		push({
			type: "setup_state",
			presets: [],
			closed_space: true,
			closed_space_websites: ["pypi.org", "registry.npmjs.org"],
			in_reply_to: "set_closed_space",
		});
		expect(list().value).toBe("pypi.org\nregistry.npmjs.org");
		expect(button("Save the list")).toBeUndefined();
	});

	it("says which line is no name, and keeps it", () => {
		state(true);
		type("*.org");
		button("Save the list")!.click();
		refuse("closed_space.websites: '*.org' is not a website's name, as in pypi.org");
		expect(told(list())).toContain("'*.org' is not a website's name");
		expect(list().value).toBe("*.org");
		button("Cancel")!.click();
		flushSync();
		expect(list().value).toBe("pypi.org");
	});

	it("takes an address for its website", () => {
		expect(websiteNames("https://a.org/x?y, B.org b.org\n\nmy.host:4873")).toEqual(["a.org", "b.org", "my.host:4873"]);
	});
});

describe("a server in the space", () => {
	const answer = (at: number | null) => push({ type: "server_reached", seq: 1, session_id: "c", port: 5173, at });

	it("opens at the port that leads to it", async () => {
		const found = reachable("c", "http://localhost:5173/a?b#c");
		expect(mocks.sent).toEqual([{ type: "reach_server", session_id: "c", port: 5173 }]);
		answer(40123);
		expect(await found).toBe("http://localhost:40123/a?b#c");
	});

	it("opens as it is when none is there, or the same number leads to it", async () => {
		for (const at of [null, 5173]) {
			const found = reachable("c", "http://127.0.0.1:5173");
			answer(at);
			expect(await found).toBe("http://127.0.0.1:5173");
		}
	});

	it("asks for no other address, and not off the computer", async () => {
		for (const url of ["https://example.com:5173/", "file:///a.html", "nonsense", "http://localhost.example.com/"])
			expect(await reachable("c", url)).toBe(url);
		expect(await reachable(null, "http://localhost:5173/")).toBe("http://localhost:5173/");
		mocks.tauri = false;
		expect(await reachable("c", "http://localhost:5173/")).toBe("http://localhost:5173/");
		expect(mocks.sent).toEqual([]);
	});

	it("does not wait for an engine that refuses, is gone or stays silent", async () => {
		const url = "http://localhost:5173/";
		const refused = reachable("c", url);
		refuse("Only the computer itself.", "reach_server");
		expect(await refused).toBe(url);
		vi.useFakeTimers();
		const silent = reachable("c", url);
		vi.advanceTimersByTime(2000);
		expect(await silent).toBe(url);
		mocks.connected = false;
		expect(await reachable("c", url)).toBe(url);
	});
});
