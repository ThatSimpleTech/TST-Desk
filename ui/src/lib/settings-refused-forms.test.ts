// @vitest-environment jsdom
//
// TD-5537: a Settings form keeps what was typed until the computer has it,
// and a refusal is explained beside the field instead of in a pop-up.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount, type Component } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion, Error as Refused, SetupState } from "./protocol";

const mocks = vi.hoisted(() => ({
	handlers: new Set<(e: DaemonEventUnion) => void>(),
	sent: [] as ClientMessageUnion[],
	connected: true,
}));

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handlers.add(handler);
		return () => mocks.handlers.delete(handler);
	},
	onConnectionState: () => () => {},
	sendToDaemon: (msg: ClientMessageUnion) => {
		if (mocks.connected) mocks.sent.push(msg);
		return mocks.connected;
	},
}));

import SettingsBudget from "./components/SettingsBudget.svelte";
import SettingsEmail from "./components/SettingsEmail.svelte";
import SettingsKeys from "./components/SettingsKeys.svelte";
import SettingsMcp from "./components/SettingsMcp.svelte";
import SettingsModels from "./components/SettingsModels.svelte";
import { claimedInline } from "./inline-errors";
import { session } from "./session-status.svelte.js";
import { resetSettings, startSettings } from "./settings.svelte.js";

let app: ReturnType<typeof mount> | null = null;
let stop: () => void = () => {};

const CARD = {
	input_price: 0,
	output_price: 0,
	cache_read_price: 0,
	context_window: 32768,
	max_output_tokens: 4096,
};

function setup(over: Partial<SetupState> = {}): SetupState {
	return {
		type: "setup_state",
		api_key_stored: true,
		active_preset: "team",
		presets: ["team"],
		has_model: true,
		tier_slugs: { brain: "a/one", worker: "a/one", validator: "a/one" },
		tier_cards: { brain: CARD, worker: CARD, validator: CARD },
		credentials: [{ id: "openrouter", name: "OpenRouter", stored: true }],
		mcp_servers: [{ id: "gh", transport: "stdio", command: ["npx", "gh"], enabled: true }],
		email: { enabled: true, host: "mail.example.com", port: 587, from_address: "desk@example.com" },
		...over,
	} as unknown as SetupState;
}

function push(event: DaemonEventUnion): DaemonEventUnion {
	for (const handler of mocks.handlers) handler(event);
	flushSync();
	return event;
}

function refuse(kind: string, message: string, fields?: Record<string, string>): DaemonEventUnion {
	const event: Refused = { type: "error", seq: 0, code: "bad_request", message, in_reply_to: kind, fields };
	return push(event as DaemonEventUnion);
}

function show(page: Component): void {
	app = mount(page, { target: document.body });
	flushSync();
}

/** The control whose <label> starts with *name*; the last one, so an Add form
 *  below the list wins. */
function field(name: string): HTMLInputElement {
	const labels = [...document.querySelectorAll("label.field")].filter(
		(label) => label.querySelector(".field-name")?.textContent?.trim() === name,
	);
	const input = labels.at(-1)?.querySelector("input");
	if (!(input instanceof HTMLInputElement)) throw new Error(`no field ${name}`);
	return input;
}

function type(input: HTMLInputElement, value: string): void {
	input.value = value;
	input.dispatchEvent(new Event("input", { bubbles: true }));
	flushSync();
}

function leave(input: HTMLInputElement): void {
	input.dispatchEvent(new FocusEvent("blur"));
	flushSync();
}

function press(name: string): void {
	const button = [...document.querySelectorAll("button")].find((b) => b.textContent?.trim() === name);
	if (!button) throw new Error(`no button ${name}`);
	button.click();
	flushSync();
}

/** What a screen reader reads with *input* as the reason it was refused. */
function reason(input: HTMLInputElement): string | null {
	if (input.getAttribute("aria-invalid") !== "true") return null;
	const words = document.getElementById(input.getAttribute("aria-describedby") ?? "");
	return words?.getAttribute("role") === "alert" ? (words.textContent ?? "") : null;
}

beforeEach(() => {
	mocks.sent = [];
	mocks.connected = true;
	resetSettings();
	stop = startSettings();
	push(setup());
});

afterEach(() => {
	if (app) unmount(app);
	app = null;
	stop();
	resetSettings();
	session.sessionId = null;
	session.boundary = null;
	document.body.innerHTML = "";
});

describe("a refused MCP server", () => {
	const URL_WORDS = "This server is on another computer.";

	it("keeps the typed server and says why beside the address", () => {
		show(SettingsMcp);
		type(field("Id"), "notes");
		press("http");
		type(field("URL"), "https://mcp.example.com/mcp");
		press("Add server");
		expect(mocks.sent.at(-1)).toMatchObject({ type: "set_mcp_server", id: "notes" });
		const event = refuse("set_mcp_server", "url: refused", { url: URL_WORDS });

		expect(field("Id").value).toBe("notes");
		expect(field("URL").value).toBe("https://mcp.example.com/mcp");
		expect(reason(field("URL"))).toBe(URL_WORDS);
		expect(claimedInline(event)).toBe(true);
	});

	it("clears the form once the server is in the list, not before", () => {
		show(SettingsMcp);
		type(field("Id"), "notes");
		press("http");
		type(field("URL"), "http://127.0.0.1:9/mcp");
		press("Add server");
		push(setup());
		expect(field("Id").value).toBe("notes");
		push(setup({ mcp_servers: [{ id: "notes", transport: "http", url: "http://127.0.0.1:9/mcp" }] } as Partial<SetupState>));
		expect(field("Id").value).toBe("");
	});

	it("keeps what was typed when the window is not connected", () => {
		show(SettingsMcp);
		type(field("Id"), "notes");
		type(field("Command"), "npx");
		mocks.connected = false;
		press("Add server");
		expect(field("Id").value).toBe("notes");
		expect(document.body.textContent).toContain("Not saved: TST Desk is not connected.");
	});

	it("keeps a refused token, names the field, and forgets it once stored", () => {
		show(SettingsMcp);
		type(field("Env var"), "API TOKEN");
		type(field("Value"), "not-a-secret");
		press("Save to keychain");
		refuse("set_mcp_secret", "name: no spaces", { name: "Use letters, digits and _ only." });
		expect(field("Value").value).toBe("not-a-secret");
		expect(reason(field("Env var"))).toBe("Use letters, digits and _ only.");

		type(field("Env var"), "API_TOKEN");
		press("Save to keychain");
		expect(reason(field("Env var"))).toBeNull();
		push(
			setup({
				mcp_servers: [
					{
						id: "gh",
						transport: "stdio",
						command: ["npx", "gh"],
						env: [{ name: "API_TOKEN", source: "keychain", stored: true }],
					},
				],
			} as Partial<SetupState>),
		);
		expect(field("Env var").value).toBe("");
		expect(field("Value").value).toBe("");
	});
});

describe("a refused key source", () => {
	it("keeps the name, key and host, and says why beside the key", () => {
		show(SettingsKeys);
		type(field("Name"), "My host");
		type(field("Key"), "not a key");
		type(field("Host"), "https://api.example.com/v1");
		press("Add source");
		const event = refuse("set_api_key", "api_key: refused", { api_key: "This doesn't look like a key." });
		expect(field("Name").value).toBe("My host");
		expect(field("Key").value).toBe("not a key");
		expect(field("Host").value).toBe("https://api.example.com/v1");
		expect(reason(field("Key"))).toBe("This doesn't look like a key.");
		expect(claimedInline(event)).toBe(true);
	});

	it("clears the form once the source is listed", () => {
		show(SettingsKeys);
		type(field("Name"), "My host");
		type(field("Host"), "https://api.example.com/v1");
		press("Add source");
		push(
			setup({
				credentials: [
					{ id: "openrouter", name: "OpenRouter", stored: true },
					{ id: "my-host", name: "My host", stored: false, base_url: "https://api.example.com/v1" },
				],
			} as Partial<SetupState>),
		);
		expect(document.querySelector<HTMLInputElement>(".add input")?.value).toBe("");
	});

	it("explains a refused name on its own row", () => {
		show(SettingsKeys);
		const name = document.querySelector<HTMLInputElement>(".row input")!;
		type(name, "x".repeat(200));
		leave(name);
		expect(mocks.sent.at(-1)).toMatchObject({ type: "set_credential", credential: "openrouter" });
		refuse("set_credential", "name: too long", { name: "Use at most 64 characters." });
		expect(name.value).toBe("x".repeat(200));
		expect(reason(name)).toBe("Use at most 64 characters.");
		expect(reason(field("Name"))).toBeNull();
	});
});

describe("refused email settings", () => {
	it("keeps the typed password and says why beside the host", () => {
		show(SettingsEmail);
		type(field("Host"), "bad host");
		type(field("Password"), "typed-once");
		press("Save");
		const event = refuse("set_email_notify", "host: refused", { host: "Use a host name, such as smtp.example.com." });
		expect(field("Host").value).toBe("bad host");
		expect(field("Password").value).toBe("typed-once");
		expect(reason(field("Host"))).toBe("Use a host name, such as smtp.example.com.");
		expect(claimedInline(event)).toBe(true);
	});

	it("forgets the password once it is stored", () => {
		show(SettingsEmail);
		type(field("Password"), "typed-once");
		press("Save");
		push(
			setup({
				email: {
					enabled: true,
					host: "mail.example.com",
					port: 587,
					from_address: "desk@example.com",
					password_stored: true,
				},
			} as Partial<SetupState>),
		);
		expect(field("Password").value).toBe("");
	});

	it("keeps a replacement password until its own answer, not another change's", () => {
		const email = {
			enabled: true,
			host: "mail.example.com",
			port: 587,
			from_address: "desk@example.com",
			password_stored: true,
		};
		const stored = (in_reply_to: string | null) => setup({ email, in_reply_to } as Partial<SetupState>);
		push(stored(null));
		show(SettingsEmail);
		type(field("Password"), "typed-again");
		press("Save");
		// A model was changed in another window: the old password still looks stored.
		push(stored(null));
		expect(field("Password").value).toBe("typed-again");
		const event = refuse("set_email_notify", "password: refused", { password: "Unlock the key store first." });
		expect(claimedInline(event)).toBe(true);
		expect(field("Password").value).toBe("typed-again");

		press("Save");
		push(stored("set_email_notify"));
		expect(field("Password").value).toBe("");
	});

	it("does not swap a port that isn't a number for another one", () => {
		show(SettingsEmail);
		type(field("Port"), "58a7");
		press("Save");
		expect(mocks.sent.some((m) => m.type === "set_email_notify")).toBe(false);
		expect(field("Port").value).toBe("58a7");
		expect(reason(field("Port"))).toBe("Must be a whole number.");
	});
});

describe("a refused model setting", () => {
	const slot = (name: string) =>
		document.querySelector<HTMLInputElement>(`input[aria-label="${name}"]`)!;

	it("keeps the typed window size and says why beside it", () => {
		show(SettingsModels);
		type(slot("Brain context window"), "2048");
		leave(slot("Brain context window"));
		expect(mocks.sent.at(-1)).toMatchObject({ type: "set_tier_context_window", context_window: 2048 });
		const event = refuse("set_tier_context_window", "too small", {
			context_window: "Must leave room for the reply.",
		});
		expect(slot("Brain context window").value).toBe("2048");
		expect(reason(slot("Brain context window"))).toBe("Must leave room for the reply.");
		expect(claimedInline(event)).toBe(true);
	});

	it("does not drop a window size that isn't a number without a word", () => {
		show(SettingsModels);
		type(slot("Brain context window"), "lots");
		leave(slot("Brain context window"));
		expect(slot("Brain context window").value).toBe("lots");
		expect(reason(slot("Brain context window"))).toBe("Must be a whole number.");
	});

	it("explains a refused model name beside it", () => {
		show(SettingsModels);
		type(slot("Worker model"), "two words");
		leave(slot("Worker model"));
		refuse("set_tier_slug", "slug: refused", { slug: "A model name has no spaces." });
		expect(slot("Worker model").value).toBe("two words");
		expect(reason(slot("Worker model"))).toBe("A model name has no spaces.");
		expect(reason(slot("Brain model"))).toBeNull();
	});
});

describe("a refused budget", () => {
	it("says why beside the amount", () => {
		session.sessionId = "s1";
		show(SettingsBudget);
		type(field("Spend"), "5");
		press("Save");
		const event = refuse("set_spend_cap", "spend_usd: refused", { spend_usd: "The budget must be 0 or more." });
		expect(field("Spend").value).toBe("5");
		expect(reason(field("Spend"))).toBe("The budget must be 0 or more.");
		expect(claimedInline(event)).toBe(true);
	});
});

describe("someone else's refusal", () => {
	it("is left to the pop-up", () => {
		show(SettingsMcp);
		const event = refuse("set_mcp_server", "refused", { url: "refused" });
		expect(claimedInline(event)).toBe(false);
	});
});
