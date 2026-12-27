// @vitest-environment jsdom
//
// The "Add a model" step renders each part of the walkthrough (TD-5172):
// URL, key, the server's model list, label and description, then the test.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, tick, unmount } from "svelte";
import type { ClientMessageUnion } from "./protocol";

const wire = vi.hoisted(() => ({ sent: [] as ClientMessageUnion[] }));

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<typeof import("./connection-status.svelte.js")>()),
	sendToDaemon: (msg: ClientMessageUnion) => {
		wire.sent.push(msg);
		return true;
	},
}));

import WizardPane from "./components/WizardPane.svelte";
import { onboarding, openAddModel, resetOnboarding } from "./onboarding.svelte.js";

let app: ReturnType<typeof mount> | null = null;

function heading(): string {
	return document.querySelector(".step-title")?.textContent?.trim() ?? "";
}

function buttons(): string[] {
	return [...document.querySelectorAll("button")].map((b) => b.textContent?.trim() ?? "");
}

beforeEach(() => {
	wire.sent.length = 0;
	resetOnboarding();
	openAddModel();
	app = mount(WizardPane, { target: document.body });
});

afterEach(async () => {
	if (app !== null) await unmount(app);
	app = null;
	document.body.replaceChildren();
	resetOnboarding();
});

describe("Add a model step", () => {
	it("starts on the server URL", async () => {
		await tick();
		expect(heading()).toBe("Add a model");
		expect(document.querySelector('input[type="url"]')).not.toBeNull();
		expect(buttons()).toContain("Continue");
	});

	it("asks for the key in a password field", async () => {
		onboarding.model.baseUrl = "https://api.example.com/v1";
		onboarding.model.sub = "key";
		await tick();
		expect(document.querySelector('input[type="password"]')).not.toBeNull();
		expect(document.body.textContent).toContain("https://api.example.com/v1");
		expect(buttons()).toContain("List models");
	});

	it("lists the server's models with size and price", async () => {
		onboarding.model.models = [
			{ id: "vendor/model-a", context_window: 128000, input_price: 3, output_price: 15 },
			{ id: "vendor/model-b" },
		];
		onboarding.model.sub = "pick";
		await tick();
		const rows = [...document.querySelectorAll('[role="option"]')].map((el) =>
			el.textContent?.replace(/\s+/g, " ").trim(),
		);
		expect(rows[0]).toContain("vendor/model-a");
		expect(rows[0]).toContain("128k");
		expect(rows[0]).toContain("$3.00 / $15.00 per M");
		expect(rows[1]).toBe("vendor/model-b");
	});

	it("names the settings the model refused", async () => {
		onboarding.model.sub = "test";
		onboarding.model.test = {
			ok: true,
			reply: "I am working.",
			detail: "",
			leftOut: ["max_tokens", "temperature"],
		};
		await tick();
		expect(document.querySelector(".hint")?.textContent).toContain("max_tokens, temperature");

		onboarding.model.test = { ok: true, reply: "I am working.", detail: "", leftOut: [] };
		await tick();
		expect(document.querySelector(".hint")).toBeNull();
	});

	it("says a window is too small, how to raise it, and checks again", async () => {
		onboarding.model.sub = "test";
		onboarding.model.test = {
			ok: true,
			reply: "I am working.",
			detail: "",
			window: {
				tokens: 4096,
				note: "",
				warning: "Ollama is giving this model 4k of memory; TST Desk needs about 32k.",
				fixes: [
					{ text: "Stop it and start it with:", command: "OLLAMA_CONTEXT_LENGTH=32768 ollama serve" },
					{ text: "Or choose another model.", command: "" },
				],
			},
		};
		await tick();
		const warning = document.querySelector('[role="alert"]');
		expect(warning?.textContent).toContain("4k of memory; TST Desk needs about 32k");
		expect(warning?.textContent).toContain("Or choose another model.");
		expect([...document.querySelectorAll("code")].map((el) => el.textContent)).toEqual([
			"OLLAMA_CONTEXT_LENGTH=32768 ollama serve",
		]);
		expect(buttons()).toContain("Continue"); // a warning, not a lock

		const again = [...document.querySelectorAll("button")].find(
			(el) => el.textContent?.trim() === "Check again",
		);
		expect(again).toBeDefined();
		again?.click();
		await tick();
		expect(wire.sent.filter((m) => m.type === "test_model")).toHaveLength(1);
		expect(document.querySelector('[role="alert"]')).toBeNull();
	});

	it("says when a larger copy of the model is used, with nothing to fix", async () => {
		onboarding.model.sub = "test";
		onboarding.model.test = {
			ok: true,
			reply: "I am working.",
			detail: "",
			window: { tokens: 32768, note: "TST Desk made a copy that holds 32k.", warning: "", fixes: [] },
		};
		await tick();
		expect(document.body.textContent).toContain("TST Desk made a copy that holds 32k.");
		expect(document.querySelector('[role="alert"]')).toBeNull();
		expect(buttons()).not.toContain("Check again");
	});

	it("names it, then shows the test reply", async () => {
		onboarding.model.slug = "vendor/model-a";
		onboarding.model.label = "model-a";
		onboarding.model.sub = "label";
		await tick();
		const label = document.querySelector<HTMLInputElement>('input[maxlength="40"]');
		expect(label?.value).toBe("model-a");
		expect(buttons()).toContain("Save model");

		onboarding.model.sub = "test";
		onboarding.model.test = { ok: true, reply: "I am working.", detail: "" };
		await tick();
		expect(document.body.textContent).toContain("It replied: “I am working.”");
		expect(buttons()).toContain("Continue");
	});
});

describe("Find models on this computer (TD-5180)", () => {
	const ollama = {
		name: "Ollama",
		base_url: "http://127.0.0.1:11434/v1",
		models: [{ id: "llama3.2:3b" }, { id: "qwen3:8b" }],
	};

	it("offers the button on the URL step", async () => {
		await tick();
		expect(buttons()).toContain("Scan local servers");
	});

	it("lists what answered, and a click opens its model list", async () => {
		onboarding.model.scan = { servers: [ollama], checked: [ollama.base_url] };
		await tick();
		const found = [...document.querySelectorAll<HTMLButtonElement>(".scan .preset")];
		expect(found.map((b) => b.textContent?.replace(/\s+/g, " ").trim())).toEqual([
			"Ollama 2 models · http://127.0.0.1:11434/v1",
		]);
		expect(buttons()).toContain("Scan again");
		found[0].click();
		await tick();
		expect(onboarding.model.sub).toBe("pick");
		expect(document.body.textContent).toContain("2 models at");
		expect(buttons()).toContain("qwen3:8b");
	});

	it("says which ports it checked when nothing answered", async () => {
		onboarding.model.scan = {
			servers: [],
			checked: ["http://127.0.0.1:11434/v1", "http://127.0.0.1:1234/v1"],
		};
		await tick();
		expect(document.body.textContent).toContain("No local servers found (ports 11434, 1234)");
	});

	it("says the list is empty when config names no servers", async () => {
		onboarding.model.scan = { servers: [], checked: [] };
		await tick();
		expect(document.body.textContent).toContain("No local servers configured.");
	});
});
