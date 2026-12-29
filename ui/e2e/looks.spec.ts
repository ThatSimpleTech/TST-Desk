import { expect, test, type Page } from "@playwright/test";
import { installShell, runCommand, runtime } from "./support";

// TD-5567: the look is on <html> in the very first frame, with the picked
// theme in Modern and Retro, a pick holds through a reload, and each look
// comes back with its own background. The first frame is read by a script that
// runs before any of the page's own. And Tab goes through Modern's window in
// the order it is seen.

type First = { look: string | null; theme: string | null };

/** What <html> said in the page's first drawn frame. */
async function firstPaint(page: Page): Promise<First> {
	return page.evaluate(() => (window as unknown as { __firstPaint: Promise<First> }).__firstPaint);
}

async function firstFrame(page: Page): Promise<string | null> {
	return (await firstPaint(page)).look;
}

test.beforeEach(async ({ page }) => {
	await page.addInitScript(() => {
		(window as unknown as { __firstPaint: Promise<First> }).__firstPaint = new Promise((done) => {
			const look = (): void => {
				const root = document.documentElement;
				if (document.body === null) requestAnimationFrame(look);
				else done({ look: root.getAttribute("data-look"), theme: root.getAttribute("data-theme") });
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

test("a picked theme is there in the first frame of Modern and Retro", async ({ page }) => {
	const start = async (look: string): Promise<First> => {
		await page.evaluate((id) => {
			localStorage.setItem("tst-desk:look", id);
			localStorage.setItem("tst-desk:theme", "dark");
		}, look);
		await page.reload();
		await expect(page.getByRole("textbox", { name: "Filter sessions" })).toBeVisible();
		await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
		return firstPaint(page);
	};
	for (const look of ["modern", "retro"]) expect(await start(look)).toEqual({ look, theme: "dark" });
	expect((await start("classic")).look).toBe("classic");
});

test("Tab reaches the folder and Stop computer use after everything else in Modern, before it in Classic", async ({ page }) => {
	/** Which of these Tab still comes to, in order, from the search field over the list to the end of the page. */
	const after = async (): Promise<string[]> => {
		const search = page.getByRole("textbox", { name: "Filter sessions" });
		await expect(search).toBeVisible();
		await search.focus();
		const names: string[] = [];
		for (let i = 0; i < 120; i++) {
			await page.keyboard.press("Tab");
			const name = await page.evaluate(() => {
				const at = document.activeElement;
				if (at === null || at === document.body) return null;
				if (at.matches('[data-part~="workspace-button"]')) return "folder";
				if (at.matches('[data-part~="screen-stop"]')) return "stop";
				return at.getAttribute("aria-label") ?? at.tagName;
			});
			if (name === null || name === "Open command palette") break;
			names.push(name);
		}
		return names.filter((name) => ["Session rail width", "folder", "stop"].includes(name));
	};
	// The walk through Settings may have left computer use off, and its button with it.
	await expect(page.locator('[data-part~="workspace-button"]')).toBeVisible();
	const stop = (await page.locator('[data-part~="screen-stop"]').count()) > 0 ? ["stop"] : [];
	expect(await after()).toEqual(["Session rail width", "folder", ...stop]);
	await runCommand(page, "Classic look");
	await expect(page.locator("html")).toHaveAttribute("data-look", "classic");
	expect(await after()).toEqual(["Session rail width"]);
});
