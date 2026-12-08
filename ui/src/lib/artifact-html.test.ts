// @vitest-environment jsdom
//
// TD-5262: what an HTML artifact preview is cleaned of before it is shown.
// The frame runs no script and loads nothing already; these are the things
// that could still reach out when a person clicks, or without one.

import { describe, expect, it } from "vitest";

import { artifactPreviewSrcdoc, sanitizeArtifactHtml, STATIC_PREVIEW_NOTE } from "./artifact-html";
import { HTML_PREVIEW_CSP, HTML_PREVIEW_SANDBOX } from "./artifacts";

const PIXEL = "data:image/png;base64,iVBORw0KGgo=";

describe("sanitizeArtifactHtml", () => {
	it.each([
		["a meta refresh", '<meta http-equiv="refresh" content="0;url=https://evil.example/">', ["<meta", "evil.example"]],
		["a base tag", '<base href="https://evil.example/">', ["<base", "evil.example"]],
	])("strips surprise navigation: %s", (_name, hostile, gone) => {
		const clean = sanitizeArtifactHtml(hostile);
		for (const fragment of gone) expect(clean).not.toContain(fragment);
	});

	it("preserves interactive scripts, forms, data-* attributes, canvas, SVG, and anchor links", () => {
		const interactive =
			'<style>h1{color:blue}</style>' +
			'<canvas id="c" data-mode="live"></canvas>' +
			'<form><input name="q"><button type="button" onclick="run()">Go</button></form>' +
			'<a href="#section">Jump</a>' +
			'<script>document.getElementById("c").dataset.ready = "1";</script>';
		const clean = sanitizeArtifactHtml(interactive);
		expect(clean).toContain("<script>");
		expect(clean).toContain("<form>");
		expect(clean).toContain('data-mode="live"');
		expect(clean).toContain('href="#section"');
		expect(clean).toContain("h1{color:blue}");
	});

	it("keeps an inline image, headings, tables and inline styles", () => {
		const clean = sanitizeArtifactHtml(
			`<h1 style="color: red">Report</h1><table><tr><td>1</td></tr></table><img src="${PIXEL}" alt="chart">`,
		);
		expect(clean).toContain("<h1");
		expect(clean).toContain("color: red");
		expect(clean).toContain("<table>");
		expect(clean).toContain(`src="${PIXEL}"`);
	});

	it("leaves plain text and an empty string as they are", () => {
		expect(sanitizeArtifactHtml("just words")).toBe("just words");
		expect(sanitizeArtifactHtml("")).toBe("");
	});
});

describe("artifactPreviewSrcdoc", () => {
	it("puts the network-blocking CSP first before user markup (first-wins)", () => {
		const srcdoc = artifactPreviewSrcdoc(
			'<meta http-equiv="refresh" content="0;url=https://evil.example/"><h1>Chart</h1><script>1+1</script>',
		);
		expect(srcdoc).toContain(HTML_PREVIEW_CSP);
		expect(srcdoc).not.toContain("evil.example");
		expect(srcdoc).toContain("<script>1+1</script>");
		expect(srcdoc.indexOf("Content-Security-Policy")).toBeLessThan(srcdoc.indexOf("<h1>Chart</h1>"));
	});

	it("keeps origin isolation (no allow-same-origin) while enabling interactive scripts", () => {
		expect(HTML_PREVIEW_SANDBOX).toContain("allow-scripts");
		expect(HTML_PREVIEW_SANDBOX).not.toContain("allow-same-origin");
		expect(STATIC_PREVIEW_NOTE).toContain("Network access is disabled");
	});
});
