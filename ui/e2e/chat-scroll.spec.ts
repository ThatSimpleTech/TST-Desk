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
				'<div id="activity" style="display:flex;flex-direction:column;width:300px;height:600px"></div>' +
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
