import { expect, test, type Page } from "@playwright/test";
import { installShell, runCommand, runtime } from "./support";

// TD-5567: the look is on <html> in the very first frame, a pick holds
// through a reload, and each look comes back with its own background. The
// first frame is read by a script that runs before any of the page's own.

/** What <html> said in the page's first drawn frame. */
async function firstFrame(page: Page): Promise<string | null> {
	return page.evaluate(() => (window as unknown as { __firstLook: Promise<string | null> }).__firstLook);
}

test.beforeEach(async ({ page }) => {
	await page.addInitScript(() => {
		(window as unknown as { __firstLook: Promise<string | null> }).__firstLook = new Promise((done) => {
			const look = (): void => {
				if (document.body === null) requestAnimationFrame(look);
				else done(document.documentElement.getAttribute("data-look"));
			};
			requestAnimationFrame(look);
		});
	});
	await installShell(page, runtime());
	await expect(page.getByRole("textbox", { name: "Filter sessions" })).toBeVisible();
});

test("a fresh device starts in Modern, before the first frame", async ({ page }) => {
	expect(await firstFrame(page)).toBe("modern");
	await expect(page.locator("html")).toHaveAttribute("data-look", "modern");
});

test("a look picked in Settings holds through a reload, with its own background", async ({ page }) => {
	await page.getByRole("button", { name: /Open settings/ }).click();
	const look = page.getByRole("radiogroup", { name: "Look" });
	const background = page.getByRole("radiogroup", { name: "Background", exact: true });
	await expect(look.getByRole("radio", { name: "Modern" })).toBeChecked();
	await expect(background.getByRole("radio", { name: "Off" })).toBeChecked();

	await look.getByRole("radio", { name: "Modern" }).press("ArrowRight");
	await expect(look.getByRole("radio", { name: "Classic" })).toBeFocused();
	await expect(page.locator("html")).toHaveAttribute("data-look", "classic");
	await expect(background.getByRole("radio", { name: "Halo" })).toBeChecked();
	await background.getByRole("radio", { name: "Aurora" }).click();

	await page.reload();
	await expect(page.getByRole("textbox", { name: "Filter sessions" })).toBeVisible();
	expect(await firstFrame(page)).toBe("classic");
	await runCommand(page, "Retro look");
	await expect(page.locator("html")).toHaveAttribute("data-look", "retro");
	await page.getByRole("button", { name: /Open settings/ }).click();
	await expect(background.getByRole("radio", { name: "Off" })).toBeChecked();
	await look.getByRole("radio", { name: "Classic" }).click();
	await expect(background.getByRole("radio", { name: "Aurora" })).toBeChecked();
});
