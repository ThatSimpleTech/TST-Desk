// @vitest-environment jsdom
//
// TD-5595: what a model that takes in little at once is good for, when it is added and in
// Settings → Model. It is a sentence, never a lock.

import { afterEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, TierCard } from "./protocol";

const mocks = vi.hoisted(() => ({ sent: [] as ClientMessageUnion[] }));

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<typeof import("./connection-status.svelte.js")>()),
	sendToDaemon: (msg: ClientMessageUnion) => (mocks.sent.push(msg), true),
}));

import SettingsModels from "./components/SettingsModels.svelte";
import WizardPane from "./components/WizardPane.svelte";
import { windowLine } from "./model-card";
import { onboarding, openAddModel, pickModel, resetOnboarding } from "./onboarding.svelte.js";
import { settings } from "./settings.svelte.js";

const SMALL =
	"This model takes in 16,000 tokens at once: good for small jobs on a few files. " +
	"Long jobs and large projects go better from 32,000 up.";

function card(context_window: number): TierCard {
	return {
		input_price: 0,
		output_price: 0,
		cache_read_price: 0,
		context_window,
		max_output_tokens: 4096,
	};
}

let shown: ReturnType<typeof mount> | null = null;

function show(what: typeof WizardPane | typeof SettingsModels): void {
	shown = mount(what, { target: document.body });
	flushSync();
}

/** How often the page says how much a model takes in. */
function said(): string[] {
	return [...document.querySelectorAll("p")]
		.map((p) => p.textContent?.trim() ?? "")
		.filter((text) => text.startsWith("This model takes in"));
}

afterEach(async () => {
	if (shown !== null) await unmount(shown);
	shown = null;
	document.body.replaceChildren();
	mocks.sent = [];
	resetOnboarding();
	settings.hasModel = false;
	settings.activePreset = "";
	settings.presets = [];
	settings.tierSlugs = {};
	settings.tierCards = {};
});

describe("windowLine", () => {
	it("says what a small window is good for", () => {
		expect(windowLine(16_384)).toBe(SMALL);
		expect(windowLine(16_000)).toBe(SMALL);
		expect(windowLine(8_192)).toBe(
			"This model takes in 8,000 tokens at once: good for questions and single files. " +
				"Long jobs and large projects go better from 32,000 up.",
		);
		expect(windowLine(31_999)).toContain("takes in 31,000 tokens at once: good for small jobs");
	});

	it("says nothing from 32,000 up, or when it is not known", () => {
		for (const tokens of [32_000, 32_768, 1_048_576, null, undefined]) {
			expect(windowLine(tokens)).toBeNull();
		}
	});
});

describe("Add a model", () => {
	it("says it where the picked model gets its name, and lets it be saved", () => {
		openAddModel();
		onboarding.model.baseUrl = "http://localhost:1234/v1";
		show(WizardPane);
		pickModel({ id: "little", context_window: 16_384 });
		flushSync();
		expect(said()).toEqual([SMALL]);
		const save = [...document.querySelectorAll("button")].find(
			(button) => button.textContent?.trim() === "Save model",
		);
		expect(save?.disabled).toBe(false);
	});

	it("says nothing about a larger one, or one whose size nobody told", () => {
		openAddModel();
		show(WizardPane);
		for (const context_window of [200_000, null]) {
			pickModel({ id: "other", context_window });
			flushSync();
			expect(said()).toEqual([]);
		}
	});
});

describe("Settings → Model", () => {
	function setUp(brain: number, worker: number): void {
		settings.hasModel = true;
		settings.activePreset = "home";
		settings.presets = ["home"];
		settings.tierSlugs = { brain: "a", worker: "b", validator: "a" };
		settings.tierCards = { brain: card(brain), worker: card(worker), validator: card(brain) };
		show(SettingsModels);
	}

	it("says it once for a model with one window", () => {
		setUp(16_000, 16_000);
		expect(said()).toEqual([SMALL]);
	});

	it("says it for a role with a smaller window than the Brain's", () => {
		setUp(200_000, 16_000);
		expect(said()).toEqual([SMALL]);
	});

	it("says nothing when there is room", () => {
		setUp(200_000, 32_768);
		expect(said()).toEqual([]);
	});
});
