import { expect, type Page, test } from "@playwright/test";

// TD-5469: only the reader takes the chat away from its end, and then it stays
// where they went.

const PAGE = "/__td5469-chat-scroll";

test.beforeEach(async ({ page }) => {
	await page.route(`**${PAGE}`, (route) =>
		route.fulfill({
			contentType: "text/html",
			body:
				'<!doctype html><html><head><meta charset="utf-8">' +
				'<meta name="viewport" content="width=device-width,initial-scale=1"></head>' +
				'<body style="flex-direction:row;margin:0">' +
				'<div id="chat" style="display:flex;flex-direction:column;flex:1;min-width:0;height:600px"></div>' +
				'<div id="activity" style="display:flex;flex-direction:column;width:25vw;height:600px"></div>' +
				'<script type="module" src="/src/lib/components/chat/ChatAndActivity.harness.svelte.ts"></script>' +
				"</body></html>",
		}),
	);
	await page.goto(PAGE);
	await page.waitForFunction(() => window.__chatHarness !== undefined);
});

const view = (page: Page) => page.evaluate(() => window.__chatHarness!.view());

/** One click on a turn's header in the Activity pane. */
async function pressTurn(page: Page, turn: number): Promise<void> {
	// Its list is windowed: the header is drawn once it is scrolled near.
	await page.locator(".timeline").evaluate((el, n) => (el.scrollTop = (n - 4) * 32), turn);
	await page.getByRole("button", { name: `Turn ${turn} ask ${turn}`, exact: true }).click();
	await page.waitForTimeout(700);
}

for (const [turns, pressed] of [
	[8, [1, 3, 5]],
	[15, [1, 4, 8, 12]],
	[30, [1, 6, 15, 24]],
] as const) {
	for (const turn of pressed) {
		test(`a chat of ${turns} turns just opened: one click shows turn ${turn}`, async ({ page }) => {
			const opened = await page.evaluate((n) => window.__chatHarness!.open(n), turns);
			expect(opened).toMatchObject({ last: turns * 2, letGo: false });
			expect(opened.fromEnd).toBeLessThanOrEqual(1);
			await pressTurn(page, turn);
			expect(await view(page)).toMatchObject({ first: turn * 2 - 1, letGo: true });
		});
	}
}

test("a turn that is on the last screen leaves the chat at its end", async ({ page }) => {
	await page.evaluate(() => window.__chatHarness!.open(8));
	await page.locator("#chat").evaluate((el) => (el.style.height = "1400px"));
	await page.waitForTimeout(300);
	await pressTurn(page, 8);
	const after = await view(page);
	expect(after).toMatchObject({ last: 16, letGo: false });
	expect(after.fromEnd).toBeLessThanOrEqual(1);
});

// Looking back while a reply is being written, each way a reader can. Moved by
// the clock, one step a frame, as the hand does it.

const RATES = [0, 100, 400];
const TRIES = 5;

const atRest = (page: Page) =>
	page.locator("#chat .scroll").evaluate(async (el) => {
		for (let still = 0, top = -1; still < 6; top = el.scrollTop) {
			await new Promise(requestAnimationFrame);
			still = el.scrollTop === top ? still + 1 : 0;
		}
	});

type Hand = (page: Page) => Promise<void>;

async function steps(count: number, each: (n: number) => Promise<unknown>): Promise<void> {
	const sent: Promise<unknown>[] = [];
	for (let n = 1; n <= count; n++) {
		sent.push(each(n));
		await new Promise((resolve) => setTimeout(resolve, 16));
	}
	await Promise.all(sent);
}

/** Two fingers on a trackpad, or a mouse wheel. */
const wheel =
	(count: number, px: number): Hand =>
	async (page) => {
		const cdp = await page.context().newCDPSession(page);
		await steps(count, () =>
			cdp.send("Input.dispatchMouseEvent", { type: "mouseWheel", x: 300, y: 300, deltaX: 0, deltaY: -px }),
		);
		await cdp.detach();
	};

/** One finger put down on the chat and drawn down the screen. */
const finger =
	(px: number, speed: number): Hand =>
	async (page) => {
		const cdp = await page.context().newCDPSession(page);
		const at = (y: number) => [{ x: 150, y: 150 + y, id: 1, radiusX: 8, radiusY: 8, force: 0.5 }];
		await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: at(0) });
		const count = Math.ceil((px / speed) * 60);
		await steps(count, (n) =>
			cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: at((px * n) / count) }),
		);
		await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
		await cdp.detach();
	};

const pageUp: Hand = async (page) => {
	await page.locator(".scroll").focus();
	await page.keyboard.press("PageUp");
};

function readers(hands: Record<string, Hand>): void {
	for (const [name, hand] of Object.entries(hands)) {
		for (const speed of RATES) {
			test(`${name}, a reply written at ${speed} characters a second: the chat lets go`, async ({ page }) => {
				await page.evaluate(() => window.__chatHarness!.open(8));
				await page.evaluate((s) => window.__chatHarness!.write(s), speed);
				const stayed: string[] = [];
				for (let n = 0; n < TRIES; n++) {
					const latest = page.locator("#chat .jump");
					if (await latest.count()) {
						// A flick runs on after the finger is up.
						await atRest(page);
						await latest.click();
					}
					await page.waitForTimeout(400 + 23 * n);
					expect(await view(page)).toMatchObject({ letGo: false });
					await hand(page);
					await page.waitForTimeout(500);
					const after = await view(page);
					stayed.push(after.letGo && after.fromEnd > 20 ? "stayed" : `back, ${after.fromEnd} px from the end`);
				}
				expect(stayed).toEqual(Array(TRIES).fill("stayed"));
			});
		}
	}
}

test.describe("a reader who looks back", () => {
	readers({
		"a slow trackpad": wheel(30, 4),
		"a quick trackpad": wheel(12, 25),
		"one notch of a mouse wheel": wheel(1, 100),
		"Page Up": pageUp,
	});
});

test.describe("a reader who looks back, on a phone", () => {
	test.use({ viewport: { width: 412, height: 839 }, isMobile: true, hasTouch: true });
	readers({
		"a short careful drag": finger(110, 400),
		"an ordinary swipe": finger(300, 1000),
		"a flick": finger(350, 2500),
	});
});
