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
		fontSizes: { standard: 16 * share, fixed: Math.round(13 * share) },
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

/** Every test shares one engine, and the walk through Settings leaves its approvals off. */
async function askAgain(page: Page): Promise<void> {
	await page.keyboard.press("ControlOrMeta+,");
	const settings = page.getByRole("dialog", { name: "Settings" });
	await settings.getByRole("combobox", { name: "Settings page" }).selectOption({ label: "Policy" });
	const skip = settings.getByRole("switch", { name: "Dangerously skip permissions" });
	if ((await skip.getAttribute("aria-checked")) === "true") await skip.click();
	await expect(skip).toHaveAttribute("aria-checked", "false");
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

	// The last message, with the list written and nothing waiting. This job
	// ends paused, and its notice takes room too until it is read.
	const last = page.getByText(runtime().reply).last();
	const end = page.getByText("Paused: the agent stopped twice");
	await expect(page.getByText("Session paused")).toBeVisible();
	await page.setViewportSize(SIDEWAYS);
	await expect.poll(() => tappable(end)).toBe(true);
	await page.getByRole("button", { name: "Dismiss Session paused" }).click();
	for (const size of [SIDEWAYS, UPRIGHT]) {
		await page.setViewportSize(size);
		await expect.poll(() => tappable(last)).toBe(true);
	}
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
