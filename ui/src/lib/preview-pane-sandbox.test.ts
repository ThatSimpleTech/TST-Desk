// @vitest-environment jsdom
//
// TD-5266: the Grok preview's frame really carries its sandbox once the
// component is on the page. A source check is not enough: Svelte can drop
// an empty attribute when it is written as an expression.

import { afterEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

vi.mock("@tauri-apps/api/core", () => ({ convertFileSrc: (path: string) => `asset://localhost/${encodeURIComponent(path)}` }));

import PreviewPane from "./components/PreviewPane.svelte";
import { grok } from "./grok.svelte.js";

let app: ReturnType<typeof mount> | null = null;

afterEach(async () => {
	if (app !== null) await unmount(app);
	app = null;
	document.body.replaceChildren();
	grok.preview = null;
});

describe("the Grok preview frame", () => {
	it.each(["url", "html", "pdf"] as const)("carries the interactive local-preview sandbox for a %s", (kind) => {
		grok.preview = {
			kind,
			title: "Page",
			url: "http://127.0.0.1:5173/",
			path: null,
		} as unknown as typeof grok.preview;
		app = mount(PreviewPane, { target: document.body });
		flushSync();
		const frame = document.querySelector("iframe");
		expect(frame).not.toBeNull();
		expect(frame!.hasAttribute("sandbox")).toBe(true);
		const tokens = (frame!.getAttribute("sandbox") ?? "").split(/\s+/).filter(Boolean);
		expect(tokens).toContain("allow-scripts");
		expect(tokens).toContain("allow-forms");
		expect(tokens).toContain("allow-same-origin");
		expect(tokens).not.toContain("allow-top-navigation");
	});

	// A page the agent wrote, with the origin its file is served from, could
	// read other files served from there; the Artifacts pane leaves it out too.
	it.each([
		["html", "/work/app/page.html", false],
		["pdf", "/work/app/report.pdf", true],
	] as const)("gives a %s file of the project an origin only where it is needed", async (kind, path, origin) => {
		vi.stubGlobal("__TAURI_INTERNALS__", {});
		grok.preview = { kind, title: "Page", url: null, path } as unknown as typeof grok.preview;
		app = mount(PreviewPane, { target: document.body });
		await vi.waitFor(() => {
			flushSync();
			expect(document.querySelector("iframe")).not.toBeNull();
		});
		const tokens = document.querySelector("iframe")!.getAttribute("sandbox")!.split(" ");
		expect(tokens).toContain("allow-scripts");
		expect(tokens.includes("allow-same-origin")).toBe(origin);
		vi.unstubAllGlobals();
	});
});
