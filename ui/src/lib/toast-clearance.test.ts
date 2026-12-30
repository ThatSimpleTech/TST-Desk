// @vitest-environment jsdom
//
// TD-5611: a notice lay on "Allow it and go on". It stands above whatever asks,
// follows it, and is never pushed off the screen.

import { readFileSync } from "node:fs";
import { afterEach, expect, it, vi } from "vitest";
import { clearance, watchClearance } from "./toast-clearance";

const seen: Element[] = [];
let resized = (): void => {};

function stand(className: string, top: number, marked = true): HTMLElement {
	const el = document.createElement("footer");
	el.className = className;
	if (marked) el.dataset.toastsAbove = "";
	el.getClientRects = () => [{}] as unknown as DOMRectList;
	el.getBoundingClientRect = () => ({ top }) as DOMRect;
	document.querySelector("main")!.append(el);
	return el;
}

afterEach(() => {
	document.body.replaceChildren();
	seen.length = 0;
	vi.unstubAllGlobals();
});

it.each(["HeldAsksBar", "ApprovalBar", "QuestionBar", "PlanReviewBar", "SteeringProposalBar", "ScheduleProposalBar", "MemoryProposalBar", "WorkspaceTrustCard"])(
	"%s keeps notices off itself",
	(name) => {
		const source = readFileSync(`src/lib/components/${name}.svelte`, "utf8");
		const bars = source.match(/<footer class="[a-z-]+-(bar|chip)"[^>]*(>[^<]*)?/g) ?? [];
		expect(bars.length).toBeGreaterThan(0);
		for (const bar of bars) expect(bar).toContain("data-toasts-above");
	},
);

it("starts above the highest that asks, also above one that comes while a notice stands", () => {
	vi.stubGlobal(
		"ResizeObserver",
		class {
			constructor(run: () => void) {
				resized = run;
			}
			observe(el: Element): void {
				seen.push(el);
			}
			disconnect(): void {}
		},
	);
	document.body.innerHTML = "<main><div id='chat'></div></main>";
	const told: number[] = [];
	const stop = watchClearance((px) => told.push(px));
	expect(told).toEqual([0]);
	// The chat gives its room to the card.
	expect(seen).toContain(document.querySelector("#chat"));
	stand("held-bar", window.innerHeight - 347);
	resized();
	expect(told.at(-1)).toBe(347);
	expect(clearance(600, [])).toBe(0);
	stop();
});

it("stays on the screen where there is little room above, in every look", () => {
	const rule = /bottom: min\([^;]*calc\(100% - var\(--own-height, 0px\)[^;]*;/;
	expect(readFileSync("src/lib/ToastStack.svelte", "utf8")).toMatch(rule);
	expect(readFileSync("src/lib/looks/retro.css", "utf8")).toMatch(rule);
});
