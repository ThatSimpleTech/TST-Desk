// @vitest-environment jsdom
//
// TD-5537: the setup card scrolls inside a short window with its buttons in
// view, and says a failed check aloud, on the field to correct. Also "Add
// app" in Computer use, which wore the browser's own grey in dark mode.

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { mount, tick, unmount } from "svelte";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import WizardPane from "./components/WizardPane.svelte";
import { onboarding, openAddModel, resetOnboarding } from "./onboarding.svelte.js";

let app: ReturnType<typeof mount> | null = null;

function source(component: string): string {
	return readFileSync(resolve(process.cwd(), `src/lib/components/${component}`), "utf-8");
}

/** The declarations of the first rule that starts with *selector*. */
function rule(component: string, selector: string): string {
	const css = source(component).split("<style>")[1] ?? "";
	const at = css.indexOf(`\n\t${selector} {`);
	if (at < 0) throw new Error(`no rule for ${selector} in ${component}`);
	return css.slice(at, css.indexOf("}", at));
}

async function settle(): Promise<void> {
	await tick();
	await tick();
}

beforeEach(async () => {
	resetOnboarding();
	openAddModel();
	app = mount(WizardPane, { target: document.body });
	await settle();
});

afterEach(async () => {
	if (app !== null) await unmount(app);
	app = null;
	document.body.replaceChildren();
	resetOnboarding();
});

/** The words a screen reader says at once, and reads again with *input*. */
function announced(input: HTMLInputElement): string | null {
	const words = document.getElementById(input.getAttribute("aria-describedby") ?? "");
	if (words?.getAttribute("role") !== "alert") return null;
	return input.getAttribute("aria-invalid") === "true" ? (words.textContent?.trim() ?? "") : null;
}

describe("a failed check on the setup card", () => {
	it("is announced and tied to the server URL, which gets the focus", async () => {
		const url = document.querySelector<HTMLInputElement>('input[type="url"]')!;
		expect(announced(url)).toBeNull();
		onboarding.model.listError = "Nothing answered at that address.";
		await settle();
		expect(announced(url)).toBe("Nothing answered at that address.");
		expect(document.activeElement).toBe(url);
	});

	it("is announced and tied to the key on the key step", async () => {
		onboarding.model.sub = "key";
		await settle();
		onboarding.model.listError = "The server refused this key.";
		await settle();
		const key = document.querySelector<HTMLInputElement>('input[type="password"]')!;
		expect(announced(key)).toBe("The server refused this key.");
		expect(document.activeElement).toBe(key);
	});

	it("is announced and tied to the label when the model can't be saved", async () => {
		onboarding.model.sub = "label";
		await settle();
		onboarding.model.addError = "There is already a model with this name.";
		await settle();
		const label = document.querySelector<HTMLInputElement>('input[maxlength="40"]')!;
		expect(announced(label)).toBe("There is already a model with this name.");
	});

	it("says how the connection test went", async () => {
		onboarding.model.sub = "test";
		onboarding.model.test = { ok: false, reply: "", detail: "No reply." };
		await settle();
		expect(document.querySelector('[role="alert"]')?.textContent?.trim()).toBe("No reply.");
	});
});

describe("the setup card in a short window", () => {
	it("scrolls inside the window", () => {
		expect(rule("WizardPane.svelte", ".wizard")).toMatch(/max-height: calc\(100dvh - /);
		expect(rule("WizardPane.svelte", ".wizard")).toContain("overflow-y: auto");
	});

	it("keeps a step's buttons at its bottom edge, on its own ground", () => {
		const actions = rule("WizardPane.svelte", ".actions");
		expect(actions).toContain("position: sticky");
		expect(actions).toContain("bottom: calc(-1 * var(--space-6))");
		expect(actions).toContain("background: var(--color-lifted)");
	});
});

describe('"Add app"', () => {
	it("sets its own ground and ink, so no theme leaves the browser's grey", () => {
		const button = rule("CuPolicyPane.svelte", ".btn");
		expect(button).toMatch(/background: (transparent|var\(--color-[\w-]+\))/);
		expect(button).toContain("color: var(--color-ink)");
	});
});
