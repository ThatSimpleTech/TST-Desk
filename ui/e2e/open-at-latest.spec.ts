import { expect, test } from "@playwright/test";

// TD-5511: a chat opens at its latest message. The list guesses each row's
// height until it has drawn it, and moving the scroll for every wrong guess
// threw the view up the chat, where it took that for the reader scrolling
// away and stayed there.

const PAGE = "/__td5511-open-at-latest";

test.beforeEach(async ({ page }) => {
	await page.route(`**${PAGE}`, (route) =>
		route.fulfill({
			contentType: "text/html",
			body:
				'<!doctype html><html><head><meta charset="utf-8"></head><body>' +
				'<div id="pane" style="display:flex;flex-direction:column;width:640px;height:600px"></div>' +
				'<script type="module" src="/src/lib/components/chat/MessageList.harness.ts"></script>' +
				"</body></html>",
		}),
	);
	await page.goto(PAGE);
	await page.waitForFunction(() => window.__listHarness !== undefined);
});

for (const turns of [1, 7, 12, 14, 18, 200]) {
	test(`a chat of ${turns} turns is first seen at its end, and stays there`, async ({ page }) => {
		const list = await page.evaluate((n) => window.__listHarness!.open(n), turns);
		expect(list.seen.length).toBeGreaterThan(0);
		expect(Math.max(...list.seen)).toBeLessThanOrEqual(1);
		expect(list.fromBottom).toBeLessThanOrEqual(1);
		expect(list.jumpButton).toBe(false);
		expect(list.lastRow).toBe(String(turns * 2));
	});
}

test("a chat that fits is there from its first message", async ({ page }) => {
	await page.setViewportSize({ width: 800, height: 1100 });
	await page.evaluate(() => (document.getElementById("pane")!.style.height = "1000px"));
	for (const turns of [4, 5]) {
		const list = await page.evaluate((n) => window.__listHarness!.open(n, true), turns);
		expect(list).toMatchObject({ firstRow: "1", lastRow: String(turns * 2), jumpButton: false });
	}
});

test("a chat opened while the window is hidden is whole too", async ({ page }) => {
	await page.setViewportSize({ width: 800, height: 1100 });
	await page.evaluate(() => (document.getElementById("pane")!.style.height = "1000px"));
	const short = await page.evaluate(() => window.__listHarness!.openUnseen(5, true));
	expect(short).toMatchObject({ firstRow: "1", lastRow: "10", jumpButton: false });
	const long = await page.evaluate(() => window.__listHarness!.openUnseen(40));
	expect(long).toMatchObject({ lastRow: "80", jumpButton: false });
});

test("scrolling up still leaves the end, and the button goes back to it", async ({ page }) => {
	await page.evaluate(() => window.__listHarness!.open(40));
	const scroll = page.locator(".scroll");
	const top = () => scroll.evaluate((el) => el.scrollTop);
	const end = await top();
	await scroll.hover();
	await page.mouse.wheel(0, -1500);
	await expect(page.locator(".jump")).toBeVisible();
	await page.waitForTimeout(500);
	// Where the reader went, give or take the rows measured on the way.
	expect(await top()).toBeLessThan(end - 500);
	const reading = () =>
		scroll.evaluate((el) => {
			const box = el.getBoundingClientRect();
			const row = document.elementFromPoint(box.left + 60, box.top + 200)?.closest("[aria-posinset]");
			return { row: row?.getAttribute("aria-posinset"), top: Math.round(row!.getBoundingClientRect().top) };
		});
	const before = await reading();
	await page.waitForTimeout(300);
	const after = await reading();
	expect(after.row).toBe(before.row);
	expect(Math.abs(after.top - before.top)).toBeLessThanOrEqual(1);
	await page.locator(".jump").click();
	await expect(page.locator(".jump")).toBeHidden();
	await expect.poll(() => scroll.evaluate((el) => el.scrollHeight - el.clientHeight - el.scrollTop)).toBeLessThanOrEqual(1);
});

for (const count of [2, 40, 400]) {
	test(`${count} older messages come in front, and the reader stays at the first one there was (TD-5597)`, async ({ page }) => {
		const below = await page.evaluate((n) => window.__listHarness!.loadOlder(n), count);
		expect(below).not.toBeNull();
		expect(below!).toBeGreaterThanOrEqual(-1);
		expect(below!).toBeLessThan(120);
	});
}
