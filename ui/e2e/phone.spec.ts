import { expect, test, type Locator, type Page } from "@playwright/test";
import { installShell, runtime } from "./support";

/**
 * The window as a phone shows it: a touch screen, upright (412 x 839) and on
 * its side (863 x 360), with normal and with large text.
 */

const UPRIGHT = { width: 412, height: 839 };
const SIDEWAYS = { width: 863, height: 360 };

// A touch screen with a phone's own size: turning it changes the screen, not
// only the window.
test.use({ viewport: UPRIGHT, isMobile: true, hasTouch: true, deviceScaleFactor: 2 });

/** The text size set in the phone's own settings, as a share of normal. */
async function textSize(page: Page, share: number): Promise<void> {
	const cdp = await page.context().newCDPSession(page);
	await cdp.send("Page.setFontSizes", {
		fontSizes: { standard: Math.round(16 * share), fixed: Math.round(13 * share) },
	});
}

/** Whether a tap in the middle of *target* lands on it, with no scrolling. */
async function tappable(target: Locator): Promise<boolean> {
	return target.evaluate((el) => {
		const box = el.getBoundingClientRect();
		const x = box.x + box.width / 2;
		const y = box.y + box.height / 2;
		// A reply draws in its own shadow root, which answers for itself.
		const hit = (el.getRootNode() as Document | ShadowRoot).elementFromPoint(x, y);
		return box.right <= innerWidth && box.bottom <= innerHeight && hit !== null && el.contains(hit);
	});
}

const back = (page: Page): Promise<boolean> =>
	page.evaluate(() => (window as unknown as { __tstDeskOnBack: () => boolean }).__tstDeskOnBack());

/**
 * Every test shares one engine, and the walk through Settings leaves its approvals off and,
 * where it can work, the closed-off space on (TD-5592). In there a command doesn't ask.
 */
async function askAgain(page: Page): Promise<void> {
	await page.keyboard.press("ControlOrMeta+,");
	const settings = page.getByRole("dialog", { name: "Settings" });
	await settings.getByRole("combobox", { name: "Settings page" }).selectOption({ label: "Policy" });
	for (const name of ["Dangerously skip permissions", "Run commands in a closed-off space"]) {
		const unasked = settings.getByRole("switch", { name });
		if ((await unasked.getAttribute("aria-checked")) === "true") await unasked.click();
		await expect(unasked).toHaveAttribute("aria-checked", "false");
	}
	await page.keyboard.press("Escape");
	await expect(settings).toHaveCount(0);
}

test("the chat stays on screen with a list, and Approve is in view both ways up", async ({ page }) => {
	await installShell(page, runtime());
	await page.getByRole("button", { name: "Show sessions" }).click();
	await page.getByRole("button", { name: "New session" }).first().click();
	const composer = page.getByRole("textbox", { name: "Message composer" });
	await expect(composer).toBeVisible();
	await askAgain(page);
	await composer.fill(runtime().job);
	await page.getByRole("button", { name: "Send message" }).click();

	const card = page.locator("[data-approval-card]");
	await expect(card).toBeVisible();
	const approve = card.getByRole("button", { name: /^Approve/ });
	const deny = card.getByRole("button", { name: /^Deny/ });
	await expect(page.getByRole("tablist", { name: "Right pane views" })).toHaveCount(0);
	for (const size of [UPRIGHT, SIDEWAYS]) {
		await page.setViewportSize(size);
		await expect(page.getByRole("textbox", { name: "Filter sessions" })).toBeHidden();
		await expect.poll(() => tappable(approve)).toBe(true);
		expect(await tappable(deny)).toBe(true);
	}

	// A dialog over it: the notice says a card waits, and goes to it.
	await page.keyboard.press("ControlOrMeta+,");
	const settings = page.getByRole("dialog", { name: "Settings" });
	const review = page.locator(".notice--shown").getByRole("button", { name: "Review" });
	await expect(page.getByText("1 approval is waiting")).toBeVisible();
	for (const size of [UPRIGHT, SIDEWAYS]) {
		await page.setViewportSize(size);
		await expect.poll(() => tappable(settings.getByRole("button", { name: "Close" }))).toBe(true);
		expect(await tappable(settings.getByRole("combobox", { name: "Settings page" }))).toBe(true);
		expect(await tappable(review)).toBe(true);
	}
	await review.click();
	await expect(settings).toHaveCount(0);
	await expect(card).toBeFocused();
	expect(await tappable(approve)).toBe(true);

	// Back does not answer the card.
	expect(await back(page)).toBe(false);
	await expect(card).toBeVisible();
	await deny.click();
	await expect(card).toHaveCount(0);

	// The last message, with the list written and nothing waiting. This job ends
	// with its steps open: it doesn't pause (TD-5580), and its card says that some of it
	// is left, not which steps (TD-5607).
	// A notice takes room too until it is read; this job brings none, so the app is
	// asked for one.
	const last = page.getByText(runtime().reply).last();
	const end = page.getByRole("note", { name: "How the job ended" });
	const title = end.getByRole("button", { name: "Not finished. Open the tasks" });
	const line = end.getByText('Some of it is left. Write "continue" to go on.');
	await expect(title).toBeVisible();
	await expect(end).not.toContainText("Change them");
	await expect(page.getByText("Session paused")).toHaveCount(0);
	await page.evaluate(`import("/src/lib/notifications.svelte.ts").then((app) =>
		app.notify("walk", { severity: "banner", title: "Something to read", body: "It stays until it is read." }))`);
	await expect(page.getByText("Something to read")).toBeVisible();
	await page.setViewportSize(SIDEWAYS);
	await expect.poll(() => tappable(line)).toBe(true);
	await page.getByRole("button", { name: "Dismiss Something to read" }).click();
	for (const size of [SIDEWAYS, UPRIGHT]) {
		await page.setViewportSize(size);
		await expect.poll(() => tappable(title)).toBe(true);
		await expect.poll(() => tappable(line)).toBe(true);
	}
	await expect.poll(() => tappable(last)).toBe(true);
	// A tap on the title opens the tasks, which name the steps, and Back returns to the chat.
	await title.click();
	const tasks = page.getByRole("region", { name: "Task list" });
	await expect(tasks.getByText("Change them")).toBeVisible();
	await expect(tasks.getByText("Not done")).toHaveCount(2);
	expect(await back(page)).toBe(true);
	await expect(tasks).toBeHidden();
	// On its side the ending stands at the bottom of the chat, and the reply is above it.
	await page.setViewportSize(SIDEWAYS);
	await expect.poll(() => tappable(end)).toBe(true);
	await last.scrollIntoViewIfNeeded();
	await expect.poll(() => tappable(last)).toBe(true);
});

for (const [name, share] of [
	["normal", 1],
	["large", 1.5],
] as const) {
	test(`Settings is one column and Back closes what is open, with ${name} text`, async ({ page }) => {
		await installShell(page, runtime());
		await textSize(page, share);
		await expect(page.getByRole("button", { name: "Show sessions" })).toBeVisible();
		expect(await back(page)).toBe(false);

		await page.getByRole("button", { name: "Show sessions" }).click();
		await expect(page.getByRole("textbox", { name: "Filter sessions" })).toBeVisible();
		await page.keyboard.press("ControlOrMeta+,");
		const settings = page.getByRole("dialog", { name: "Settings" });
		const menu = settings.getByRole("combobox", { name: "Settings page" });
		await expect(menu).toBeVisible();
		await expect(settings.getByRole("navigation")).toBeHidden();
		const pages = await menu.locator("option").evaluateAll((all) => all.map((o) => (o as HTMLOptionElement).value));
		const tooWide: Record<string, number> = {};
		for (const value of pages) {
			await menu.selectOption(value);
			await expect(settings.getByRole("heading", { level: 1 })).toHaveCount(1);
			expect(await tappable(settings.getByRole("button", { name: "Close", exact: true })), value).toBe(true);
			const px = await settings.locator(".content").evaluate((el) => el.scrollWidth - el.clientWidth);
			if (px > 0) tooWide[value] = px;
		}
		expect(pages.length).toBeGreaterThan(10);
		expect(tooWide).toEqual({});

		expect(await back(page)).toBe(true);
		await expect(settings).toHaveCount(0);
		await expect(page.getByRole("textbox", { name: "Filter sessions" })).toBeVisible();
		expect(await back(page)).toBe(true);
		await expect(page.getByRole("textbox", { name: "Filter sessions" })).toBeHidden();
		expect(await back(page)).toBe(false);

		// A project's button stays beside its folder, however long the path is.
		await page.getByRole("button", { name: "Show sessions" }).click();
		await page.getByRole("button", { name: "Projects", exact: true }).click();
		expect(await tappable(page.getByRole("button", { name: /^(Pin|Unpin) project$/ }).first())).toBe(true);
	});
}

/** The parts of Modern's foot line that are drawn, each with where it stands. */
function footParts(page: Page): Promise<{ part: string; middle: number; left: number; right: number; height: number }[]> {
	return page.locator('[data-part~="foot"]').evaluate((foot) =>
		["workspace-button", "facts-status", "reading-stop", "facts-chip", "context-button", "cost-button", "facts-cap", "screen-stop"].flatMap((part) =>
			[...foot.querySelectorAll(`[data-part~="${part}"]`)].flatMap((el) => {
				const box = el.getBoundingClientRect();
				return box.width < 2 ? [] : [{ part, middle: box.y + box.height / 2, left: box.left, right: box.right, height: box.height }];
			}),
		),
	);
}

test("Modern: one row at the foot, two lines on the card of the work, and More at the top", async ({ page }) => {
	await installShell(page, runtime());
	await expect(page.locator("html")).toHaveAttribute("data-look", "modern");
	await page.getByRole("button", { name: "Show sessions" }).click();
	await page.getByRole("button", { name: "New session" }).first().click();
	const composer = page.getByRole("textbox", { name: "Message composer" });
	await expect(composer).toBeVisible();
	await askAgain(page);
	await composer.fill(runtime().job);
	await page.getByRole("button", { name: "Send message" }).click();
	const card = page.locator("[data-approval-card]");
	await expect(card).toBeVisible();

	// What happens now with the count at its end, and under it the task.
	const place = async (part: string) => (await page.locator(`[data-part~="${part}"]`).boundingBox())!;
	const [now, count, task] = [await place("tasks-now"), await place("tasks-count"), await place("tasks-current")];
	expect(count.x).toBeGreaterThanOrEqual(now.x + now.width);
	expect(Math.abs(count.y + count.height / 2 - now.y - now.height / 2)).toBeLessThan(6);
	expect(task.y).toBeGreaterThanOrEqual(now.y + now.height - 2);
	expect(task.x).toBeLessThanOrEqual(now.x + 1);
	await expect(page.locator('[data-part~="tasks-count"]')).toHaveText(/^\d+ of \d+$/);
	await card.getByRole("button", { name: /^Deny/ }).click();
	await expect(card).toHaveCount(0);

	for (const share of [1, 1.15]) {
		await textSize(page, share);
		for (const width of [344, 360, 384, 412, 430]) {
			await page.setViewportSize({ width, height: UPRIGHT.height });
			const where = `${width} px, letters ${share}`;
			// The line is measured again when its size has changed.
			await expect.poll(async () => Math.max(...(await footParts(page)).map((p) => p.right)), where).toBeLessThanOrEqual(width);
			const parts = await footParts(page);
			expect(parts.map((p) => p.part), where).toEqual(expect.arrayContaining(["workspace-button", "cost-button"]));
			for (const p of parts) {
				expect(Math.abs(p.middle - parts[0].middle), `${p.part}, ${where}`).toBeLessThan(5);
				expect(p.left, `${p.part}, ${where}`).toBeGreaterThanOrEqual(0);
			}
			for (const button of await page.locator('[data-part~="foot"] :is([data-part~="context-button"], [data-part~="cost-button"])').all()) {
				expect(await button.evaluate((el) => el.scrollWidth - el.clientWidth), where).toBeLessThanOrEqual(0);
			}
		}
	}
	await textSize(page, 1);

	// A folder's name that has no room: it gives way, the row and the numbers stay.
	await page.setViewportSize({ width: 344, height: UPRIGHT.height });
	const foot = page.locator('[data-part~="foot"]');
	await foot.locator('[data-part~="workspace-button"] > span:not([data-part])').evaluate((el) => {
		el.firstChild!.nodeValue = "a-folder-with-a-name-that-is-longer-than-any-phone-is-wide";
	});
	await expect(foot).toHaveAttribute("data-state", /short-folder/);
	const long = await footParts(page);
	expect(Math.max(...long.map((p) => p.right))).toBeLessThanOrEqual(344);
	for (const p of long) expect(Math.abs(p.middle - long[0].middle), p.part).toBeLessThan(5);
	await page.setViewportSize(UPRIGHT);

	// Decisions and Doctor, one tap further; the focus comes back to More.
	const more = page.locator('[data-part~="header"]').getByRole("button", { name: "More", exact: true });
	await expect(page.getByRole("button", { name: "Open decisions ledger" })).toHaveCount(0);
	await expect(page.getByRole("button", { name: "Run doctor diagnostics" })).toHaveCount(0);
	const bothOpen = async (): Promise<void> => {
		for (const name of ["Decisions", "Doctor"]) {
			await more.tap();
			const item = page.getByRole("menu", { name: "More" }).getByRole("menuitem", { name });
			expect(await tappable(item)).toBe(true);
			await item.tap();
			await expect(page.getByRole("dialog", { name })).toBeVisible();
			expect(await back(page)).toBe(true);
			await expect(page.getByRole("dialog", { name })).toHaveCount(0);
			await expect(more).toBeFocused();
		}
	};
	await bothOpen();
	await more.tap();
	await expect(page.getByRole("menu", { name: "More" })).toBeVisible();
	expect(await back(page)).toBe(true);
	await expect(page.getByRole("menu", { name: "More" })).toHaveCount(0);
	expect(await back(page)).toBe(false);

	// With a background the sheet of the chat stands higher than the page: the
	// menu opens over it, and a tap goes to the menu, not to the chat.
	await page.keyboard.press("ControlOrMeta+,");
	const settings = page.getByRole("dialog", { name: "Settings" });
	await settings.getByRole("combobox", { name: "Settings page" }).selectOption({ label: "Appearance" });
	await settings.getByRole("radiogroup", { name: "Background", exact: true }).getByRole("radio", { name: "Deep space" }).tap();
	await page.keyboard.press("Escape");
	await expect(settings).toHaveCount(0);
	const notice = page.getByRole("button", { name: /^Dismiss / });
	for (let left = await notice.count(); left > 0; left -= 1) await notice.first().tap();
	await page.getByRole("button", { name: "Show sessions" }).click();
	await page.getByRole("button", { name: "New session" }).first().click();
	await expect(composer).toBeVisible();
	await expect(page.locator('main[data-state~="backdrop"]')).toBeVisible();
	await bothOpen();
});
