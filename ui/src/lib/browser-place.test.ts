// @vitest-environment jsdom
//
// TD-5471: the browser page is a native view drawn above all HTML in the
// window. These are the rules for when it is shown over the Browser pane and
// when it is parked out of view: a page left over a menu or dialog hides it.

import { beforeEach, describe, expect, it } from "vitest";
import {
	COVER_IGNORE_ATTR,
	coverPoints,
	createPlacer,
	frameGate,
	isCovered,
	placementRect,
	type PlaceRect,
} from "./browser-place";

const RECT: PlaceRect = { x: 600, y: 100, width: 400, height: 600 };

describe("placementRect", () => {
	it("rounds each edge, so the size follows the rounded edges", () => {
		expect(placementRect({ left: 600.4, top: 100.6, width: 400.3, height: 599.8 })).toEqual({
			x: 600,
			y: 101,
			width: 401,
			height: 599,
		});
	});

	it("has no place for a body with no area (its pane is closed)", () => {
		expect(placementRect({ left: 0, top: 0, width: 0, height: 0 })).toBeNull();
		expect(placementRect({ left: 10, top: 10, width: 300, height: 0.2 })).toBeNull();
	});
});

describe("the covered check", () => {
	let body: HTMLElement;
	let inside: HTMLElement;
	let menu: HTMLElement;
	let toast: HTMLElement;

	beforeEach(() => {
		document.body.innerHTML = "";
		body = document.createElement("div");
		inside = document.createElement("p");
		body.append(inside);
		menu = document.createElement("div");
		toast = document.createElement("div");
		toast.setAttribute(COVER_IGNORE_ATTR, "");
		const toastText = document.createElement("span");
		toast.append(toastText);
		document.body.append(body, menu, toast);
	});

	/** A fake `elementsFromPoint`: `over` is on top inside `area`, the body below. */
	function stack(over: Element | null, area?: (x: number, y: number) => boolean) {
		return (x: number, y: number): Element[] =>
			over !== null && (area === undefined || area(x, y)) ? [over, body, document.body] : [body, document.body];
	}

	it("is clear when the body, or something inside it, is on top everywhere", () => {
		expect(isCovered(body, RECT, stack(null))).toBe(false);
		expect(isCovered(body, RECT, stack(inside))).toBe(false);
	});

	it("is covered when a menu is on top at a single sample point", () => {
		const onlyAt = ([x, y]: [number, number]) => (px: number, py: number) => px === x && py === y;
		for (const point of coverPoints(RECT)) {
			expect(isCovered(body, RECT, stack(menu, onlyAt(point)))).toBe(true);
		}
	});

	it("is covered by the right pane's More menu in its top-right corner on a wide pane", () => {
		const wide: PlaceRect = { x: 400, y: 100, width: 1000, height: 800 };
		// The menu drops 134px into the body and ends 16px from its right edge.
		const moreMenu = (x: number, y: number) => x >= 1224 && x <= 1384 && y <= 234;
		expect(isCovered(body, wide, stack(menu, moreMenu))).toBe(true);
	});

	it("ignores a toast, and whatever is inside the toast stack", () => {
		expect(isCovered(body, RECT, stack(toast))).toBe(false);
		expect(isCovered(body, RECT, stack(toast.firstElementChild))).toBe(false);
	});

	it("is covered where nothing at all is hit (the point is off the window)", () => {
		expect(isCovered(body, RECT, () => [])).toBe(true);
	});

	it("is covered when only the document is hit, as when a modal makes the shell inert", () => {
		expect(isCovered(body, RECT, () => [document.body, document.documentElement])).toBe(true);
	});
});

interface Call {
	cmd: "place" | "park";
	tab: string;
	rect?: PlaceRect;
}

function fakeHost(fail: (call: Call) => unknown = () => undefined) {
	const calls: Call[] = [];
	const gone: string[] = [];
	const placer = createPlacer({
		place: async (tab, rect) => {
			calls.push({ cmd: "place", tab, rect });
			const error = fail({ cmd: "place", tab, rect });
			if (error !== undefined) throw error;
		},
		park: async (tab) => {
			calls.push({ cmd: "park", tab });
		},
		gone: (tab) => gone.push(tab),
	});
	return { calls, gone, placer };
}

describe("placing and parking", () => {
	it("sends nothing when the chat has no tab and nothing is shown", async () => {
		const { calls, placer } = fakeHost();
		placer.show(null);
		await placer.settled();
		expect(calls).toEqual([]);
	});

	it("places a visible, uncovered tab, and skips an unchanged rectangle", async () => {
		const { calls, placer } = fakeHost();
		placer.show({ tab: "a", rect: RECT });
		placer.show({ tab: "a", rect: { ...RECT } });
		await placer.settled();
		expect(calls).toEqual([{ cmd: "place", tab: "a", rect: RECT }]);
	});

	it("places again when the rectangle moves or resizes", async () => {
		const { calls, placer } = fakeHost();
		placer.show({ tab: "a", rect: RECT });
		placer.show({ tab: "a", rect: { ...RECT, width: 380 } });
		await placer.settled();
		expect(calls.map((c) => c.rect?.width)).toEqual([400, 380]);
	});

	it("parks when the body is covered or the pane is hidden, and places again after", async () => {
		const { calls, placer } = fakeHost();
		placer.show({ tab: "a", rect: RECT });
		placer.show(null);
		placer.show(null);
		placer.show({ tab: "a", rect: RECT });
		await placer.settled();
		expect(calls.map((c) => c.cmd)).toEqual(["place", "park", "place"]);
	});

	it("parks the old chat's tab before placing the new one on a chat switch", async () => {
		const { calls, placer } = fakeHost();
		placer.show({ tab: "a", rect: RECT });
		placer.show({ tab: "b", rect: RECT });
		await placer.settled();
		expect(calls).toEqual([
			{ cmd: "place", tab: "a", rect: RECT },
			{ cmd: "park", tab: "a" },
			{ cmd: "place", tab: "b", rect: RECT },
		]);
	});

	it("parks the old tab when the new chat has none", async () => {
		const { calls, placer } = fakeHost();
		placer.show({ tab: "a", rect: RECT });
		placer.show(null);
		await placer.settled();
		expect(calls.at(-1)).toEqual({ cmd: "park", tab: "a" });
	});

	it("sends commands one at a time, in order", async () => {
		const order: string[] = [];
		let release: () => void = () => {};
		const placer = createPlacer({
			place: (tab) =>
				new Promise<void>((resolve) => {
					order.push(`place ${tab} start`);
					release = () => {
						order.push(`place ${tab} end`);
						resolve();
					};
				}),
			park: async (tab) => {
				order.push(`park ${tab}`);
			},
			gone: () => {},
		});
		placer.show({ tab: "a", rect: RECT });
		placer.show(null);
		await Promise.resolve();
		await Promise.resolve();
		expect(order).toEqual(["place a start"]);
		release();
		await placer.settled();
		expect(order).toEqual(["place a start", "place a end", "park a"]);
	});

	it("drops a tab the host says is not open, and does not park it", async () => {
		const { calls, gone, placer } = fakeHost(() => "no_tab");
		placer.show({ tab: "a", rect: RECT });
		await placer.settled();
		expect(gone).toEqual(["a"]);
		placer.show(null);
		await placer.settled();
		expect(calls.map((c) => c.cmd)).toEqual(["place"]);
	});

	it("tries again after any other failure, rather than trusting the cache", async () => {
		let failing = true;
		const { calls, placer } = fakeHost(() => (failing ? "failed" : undefined));
		placer.show({ tab: "a", rect: RECT });
		await placer.settled();
		failing = false;
		placer.show({ tab: "a", rect: RECT });
		await placer.settled();
		expect(calls.map((c) => c.cmd)).toEqual(["place", "place"]);
	});
});

describe("when the host moves the page itself", () => {
	it("places an unchanged rectangle again after an event says the page is elsewhere", async () => {
		const { calls, placer } = fakeHost();
		placer.show({ tab: "a", rect: RECT });
		expect(placer.hostMoved("a", null, "main")).toBe(true);
		placer.show({ tab: "a", rect: RECT });
		await placer.settled();
		expect(calls.map((c) => c.cmd)).toEqual(["place", "place"]);
	});

	it("keeps the cache when the event says the page is in this window", async () => {
		const { calls, placer } = fakeHost();
		placer.show({ tab: "a", rect: RECT });
		expect(placer.hostMoved("a", "main", "main")).toBe(false);
		placer.show({ tab: "a", rect: RECT });
		await placer.settled();
		expect(calls).toHaveLength(1);
	});

	it("keeps the cache for an event about a tab this pane does not show", () => {
		const { placer } = fakeHost();
		placer.show({ tab: "a", rect: RECT });
		expect(placer.hostMoved("b", null, "main")).toBe(false);
	});

	it("treats an unknown window label as elsewhere", () => {
		const { placer } = fakeHost();
		placer.show({ tab: "a", rect: RECT });
		expect(placer.hostMoved("a", null, null)).toBe(true);
	});

	it("places again after focus or a visibility change, and still parks after one", async () => {
		const { calls, placer } = fakeHost();
		placer.show({ tab: "a", rect: RECT });
		placer.forget();
		placer.show({ tab: "a", rect: RECT });
		placer.forget();
		placer.show(null);
		await placer.settled();
		expect(calls.map((c) => c.cmd)).toEqual(["place", "place", "park"]);
	});
});

describe("frameGate", () => {
	it("runs at most once per animation frame, however often it is asked", () => {
		const frames: Array<() => void> = [];
		let runs = 0;
		const gate = frameGate(
			() => runs++,
			(callback) => frames.push(callback),
			() => {},
		);
		gate.schedule();
		gate.schedule();
		gate.schedule();
		expect(frames).toHaveLength(1);
		frames.shift()!();
		expect(runs).toBe(1);
		gate.schedule();
		expect(frames).toHaveLength(1);
	});

	it("cancel drops the pending frame", () => {
		const cancelled: number[] = [];
		const gate = frameGate(
			() => {},
			() => 7,
			(id) => cancelled.push(id),
		);
		gate.schedule();
		gate.cancel();
		expect(cancelled).toEqual([7]);
	});
});
