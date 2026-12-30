import { expect, test, type Locator, type Page } from "@playwright/test";
import {
	controlNames,
	holdReadiness,
	installShell,
	openPalette,
	readCensus,
	runCommand,
	runtime,
	writeCensus,
	type Runtime,
} from "./support";

/**
 * Walks the desktop window against a mock daemon.
 *
 * `e2e/census.json` is the list of controls each region showed. A new
 * button, field, or menu item fails this file until the census is
 * regenerated with `E2E_UPDATE_CENSUS=1` and the new control is given
 * an action in this spec (or an explicit reason it is display-only).
 */

const census: Record<string, string[]> = {};
const pageErrors: string[] = [];
let info: Runtime;

test.describe.configure({ mode: "serial" });

let page: Page;
/** Lets the daemon's word on which models can run through to the window. */
let tellReadiness: () => void;

test.beforeAll(async ({ browser }) => {
	info = runtime();
	// Clipboard access so "Copy message as markdown" can be read back.
	page = await browser.newPage({
		viewport: { width: 1280, height: 800 },
		permissions: ["clipboard-read", "clipboard-write"],
	});
	page.on("pageerror", (err) => pageErrors.push(err.message));
	tellReadiness = await holdReadiness(page, info);
	await installShell(page, info);
	await expect(page.getByRole("textbox", { name: "Filter sessions" })).toBeVisible();
	await expect(page.getByRole("dialog", { name: "First-run setup" })).toHaveCount(0);
});

test.afterAll(async () => {
	expect(pageErrors, pageErrors.join("\n")).toEqual([]);
	await page.close();
});

// The Engine page offers these two only where the Grok CLI is not installed
// (TD-5536), which is CI. Left out, the census is the same on a developer's
// machine that has it; settings-engine.test.ts presses them.
const GROK_MISSING = ["Check again", "Install Grok Build"];

async function snap(region: string, root: Locator): Promise<void> {
	const names = await controlNames(root);
	census[region] =
		region === "settings:Engine" ? names.filter((name) => !GROK_MISSING.includes(name)) : names;
}

test("opens a workspace and gets a mock reply", async () => {
	await snap("chat", page.getByRole("region", { name: "Chat pane" }));
	// Right inspector pane starts collapsed by default on desktop; one click opens it.
	await expect(page.getByRole("tablist", { name: "Right pane views" })).toHaveCount(0);
	await page.getByRole("button", { name: "Show activity pane" }).click();
	await snap("tabs", page.getByRole("tablist", { name: "Right pane views" }));
	await runCommand(page, "New session");
	const composer = page.getByRole("textbox", { name: "Message composer" });
	await expect(composer).toBeEnabled();
	await composer.fill("Say hello");
	await page.getByRole("button", { name: "Send message" }).click();
	await expect(page.getByText(info.reply)).toBeVisible();
	// The reply text shows while the turn is still finishing: Send is Stop
	// and the message actions are not drawn yet. The census is of the
	// settled chat, so wait for the turn's end, not its first words.
	await expect(page.getByRole("button", { name: "Send message" })).toBeVisible();
	await expect(page.getByRole("button", { name: "Copy message as markdown" })).toBeVisible();

	// With a session open the composer grows the model bar and the
	// attach menu.
	await snap("chat:session", page.getByRole("region", { name: "Chat pane" }));
	const attach = page.getByRole("button", { name: "Attach a file or take a photo" });
	await attach.click();
	const attachMenu = page.getByRole("menu", { name: "Add attachment" });
	await expect(attachMenu).toBeVisible();
	await snap("attach-menu", attachMenu);
	// Upload opens the OS picker and Take a photo opens the camera; both
	// leave this window, so the walk only checks they are offered.
	await attach.click();
	await expect(attachMenu).toHaveCount(0);

	await walkModelBar();
	await walkPermissions();
	await walkReadAloud();
	await walkMessageActions();
});

/**
 * Plan and the model picker each go to the daemon, and the bar only moves
 * when its tier_state comes back, so each step checks something only the
 * daemon's answer can change: aria-pressed, the chip text. There is no tier
 * chip (TD-5172); the walk seeds two labelled models and one team.
 */
async function walkModelBar(): Promise<void> {
	const bar = page.getByRole("group", { name: "Model" });
	const picker = bar.getByRole("button", { name: "Model and effort" });
	const plan = bar.getByRole("button", { name: "Plan", exact: true });

	await expect(bar.getByRole("combobox", { name: "Model tier" })).toHaveCount(0);
	await expect(plan).toHaveAttribute("title", /shows you a plan/);
	await expect(plan).toHaveAttribute("aria-pressed", "false");
	await plan.click();
	await expect(plan).toHaveAttribute("aria-pressed", "true");
	await plan.click();
	await expect(plan).toHaveAttribute("aria-pressed", "false");

	// The picker's chip reads "<model> <effort>"; the main list is the
	// labelled models with their descriptions, and the check mark is on the
	// current one.
	await expect(picker).toHaveText(/^Main Medium\s*$/);
	await picker.click();
	const menu = page.getByRole("menu", { name: "Model and effort" });
	const models = menu.getByRole("menuitemradio");
	// Nothing answers at the address of the walk's models, and the row says so in place of the
	// description once the daemon has looked. So its word waits until the description was read.
	await expect(menu.getByText("General coding and chat")).toBeVisible();
	tellReadiness();
	await expect(menu.getByRole("menuitem", { name: "How models work" })).toBeVisible();
	await expect(menu.getByRole("menuitem", { name: "Add a model" })).toBeVisible();
	await models.filter({ hasText: "Fast" }).first().click();
	await expect(picker).toHaveText(/^Fast Medium\s*$/);

	// Teams: listed only under their own submenu.
	await picker.click();
	await expect(models.filter({ hasText: "Walk team" })).toHaveCount(0);
	await menu.getByRole("menuitem", { name: /^Teams/ }).click();
	await models.filter({ hasText: "Walk team" }).first().click();
	await expect(picker).toHaveText(/^Walk team Medium\s*$/);

	await picker.click();
	await models.filter({ hasText: "Main" }).first().click();
	await expect(picker).toHaveText(/^Main Medium\s*$/);

	// TD-5242: the phone runs this window in a WebView. At a phone's width
	// the menu, and each row's "Only this chat", stay on the screen.
	await page.setViewportSize({ width: 360, height: 740 });
	await picker.click();
	const frame = await menu.boundingBox();
	expect(frame).not.toBeNull();
	expect(frame!.x).toBeGreaterThanOrEqual(0);
	expect(frame!.x + frame!.width).toBeLessThanOrEqual(360);
	const onlyHere = menu.getByRole("button", { name: /^Only this chat: / });
	expect(await onlyHere.count()).toBeGreaterThan(0);
	for (const button of await onlyHere.all()) {
		const box = await button.boundingBox();
		expect(box).not.toBeNull();
		expect(box!.x).toBeGreaterThanOrEqual(frame!.x);
		expect(box!.x + box!.width).toBeLessThanOrEqual(frame!.x + frame!.width + 0.5);
	}
	await page.keyboard.press("Escape");
	await page.setViewportSize({ width: 1280, height: 800 });

	// Effort: pick Max, the chip follows the daemon's tier_state, then back to Medium.
	await picker.click();
	await menu.getByRole("menuitem", { name: /^Effort/ }).click();
	await expect(menu.getByText("Higher effort means more thorough responses")).toBeVisible();
	await menu.getByRole("menuitemradio", { name: /^Max/ }).click();
	await expect(picker).toHaveText(/ Max\s*$/);
	await picker.click();
	await menu.getByRole("menuitem", { name: /^Effort/ }).click();
	await menu.getByRole("menuitemradio", { name: /^Medium/ }).click();
	await expect(picker).toHaveText(/ Medium\s*$/);

	// Ultracode (TD-5195): a switch on the main menu, not an effort level. It
	// stays on across an effort change, and the chip says so.
	await picker.click();
	await menu.getByRole("menuitem", { name: /^Effort/ }).click();
	await expect(menu.getByRole("menuitemradio", { name: /^Ultracode/ })).toHaveCount(0);
	await page.keyboard.press("Escape"); // back to the main menu
	const ultracode = menu.getByRole("menuitemcheckbox", { name: /^Ultracode/ });
	await expect(ultracode).toHaveAttribute("aria-checked", "false");
	await ultracode.click();
	await expect(ultracode).toHaveAttribute("aria-checked", "true");
	await menu.getByRole("menuitem", { name: /^Effort/ }).click();
	await menu.getByRole("menuitemradio", { name: /^High/ }).click();
	await expect(picker).toHaveText(/ High · Ultracode\s*$/);
	await picker.click();
	await menu.getByRole("menuitemcheckbox", { name: /^Ultracode/ }).click();
	await page.keyboard.press("Escape");
	await expect(picker).toHaveText(/ High\s*$/);
	await picker.click();
	await menu.getByRole("menuitem", { name: /^Effort/ }).click();
	await menu.getByRole("menuitemradio", { name: /^Medium/ }).click();
	await expect(picker).toHaveText(/ Medium\s*$/);
}

/** Work freely and back (TD-5586). The chip follows the daemon's word, and the
 *  line about it goes with the choice. */
async function walkPermissions(): Promise<void> {
	const chip = page.getByRole("button", { name: /^Permissions: / });
	const choices = page.getByRole("menu", { name: "Permissions" }).getByRole("menuitemradio");
	const line = page.getByText("The agent runs commands without asking you.");
	await expect(chip).toHaveText(/^Ask me\s*$/);
	await chip.click();
	await choices.filter({ hasText: "Work freely" }).click();
	await expect(chip).toHaveText(/^Work freely\s*$/);
	await expect(line).toBeVisible();

	// At a phone's width the menu stays on the screen.
	await page.setViewportSize({ width: 360, height: 740 });
	await chip.click();
	const frame = await page.getByRole("menu", { name: "Permissions" }).boundingBox();
	expect(frame).not.toBeNull();
	expect(frame!.x).toBeGreaterThanOrEqual(0);
	expect(frame!.x + frame!.width).toBeLessThanOrEqual(360);
	await page.setViewportSize({ width: 1280, height: 800 });

	// By what it does: "Ask me once, at the end" (TD-5593) begins with the same words.
	await choices.filter({ hasText: "Asks before commands" }).click();
	await expect(chip).toHaveText(/^Ask me\s*$/);
	await expect(line).toHaveCount(0);
}

/** The speaker offers its one-time download and takes no for an answer (TD-5509).
 *  The walk does not say yes: that would fetch the voice from the internet. */
async function walkReadAloud(): Promise<void> {
	const speaker = page.getByRole("button", { name: "Read aloud" });
	const offer = page.getByRole("group", { name: "Read aloud" });
	await speaker.click();
	await expect(offer.getByRole("button", { name: /^Download \d+(\.\d+)? MB$/ })).toBeVisible();
	await offer.getByRole("button", { name: "Not now" }).click();
	await expect(offer).toHaveCount(0);
}

/** Copy, Retry, Edit, Summarize from here and Restore files to here on the first
 *  exchange; Retry and Edit fork it. */
async function walkMessageActions(): Promise<void> {
	const chat = page.getByRole("region", { name: "Chat pane" });

	const copy = chat.getByRole("button", { name: "Copy message as markdown" });
	await copy.click();
	await expect(copy).toHaveAttribute("title", "Copied");
	expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(info.reply);

	// One Edit button per user row: a fork must replace the row, not add one.
	const edit = chat.getByRole("button", { name: "Edit message" });
	await chat.getByRole("button", { name: "Retry: resend your last message" }).click();
	await expect(chat.getByText("2/2", { exact: true })).toBeVisible();
	await expect(chat.getByText(info.reply)).toBeVisible();
	await expect(edit).toHaveCount(1);

	await edit.click();
	await chat.locator("textarea.edit").fill("Say hello again");
	await chat.getByRole("button", { name: "Save", exact: true }).click();
	await expect(chat.getByText("3/3", { exact: true })).toBeVisible();
	await expect(chat.getByText("Say hello again")).toBeVisible();
	await expect(chat.getByText(info.reply)).toBeVisible();
	await expect(edit).toHaveCount(1);

	await chat.getByRole("button", { name: "Previous branch" }).click();
	await expect(chat.getByText("2/3", { exact: true })).toBeVisible();
	await expect(chat.getByText("Say hello", { exact: true })).toBeVisible();
	await chat.getByRole("button", { name: "Next branch" }).click();
	await expect(chat.getByText("3/3", { exact: true })).toBeVisible();

	// TD-5125: Edit and resend offers the restore first. The walk's model
	// writes no files, so there is nothing to put back and Resend forks.
	const restore = page.getByRole("dialog", { name: "Restore files to here" });
	const nothing = restore.getByText("No change is known since this message.");
	await edit.click();
	await chat.locator("textarea.edit").fill("Say hello once more");
	await chat.getByRole("checkbox", { name: "Restore files to here too" }).check();
	await chat.getByRole("button", { name: "Save", exact: true }).click();
	await expect(nothing).toBeVisible();
	// It stands where Cancel stood until now: a press on its way there counts for
	// nothing for the time of a double press (TD-5611).
	await page.waitForTimeout(550);
	await restore.getByRole("button", { name: "Resend", exact: true }).click();
	await expect(restore).toHaveCount(0);
	await expect(chat.getByText("4/4", { exact: true })).toBeVisible();
	await expect(chat.getByText("Say hello once more")).toBeVisible();

	// TD-5109: the model's copy becomes a summary; this window keeps every row.
	// The walk's model answers with plain words, so the row says there is no
	// summary (TD-5519).
	await chat.getByRole("button", { name: "Summarize from here" }).first().click();
	await expect(page.getByText("Summary failed, messages shortened").first()).toBeAttached();
	await expect(chat.getByText("Say hello once more")).toBeVisible();

	// TD-5125: the files only, so a summarized turn still offers it. The git
	// side, with real writes, is core/tests/test_file_rewind.py.
	await chat.getByRole("button", { name: "Restore files to here" }).first().click();
	await expect(nothing).toBeVisible();
	await snap("restore", restore);
	await restore.getByRole("button", { name: "Close" }).click();
	await expect(restore).toHaveCount(0);
}

/**
 * TD-5123: read-only plan mode at a phone's width, where the chat is the
 * only pane: the chip and `/plan` turn it on, the model's plan comes up on
 * a card, and approving an edited plan ends plan mode with it pinned in
 * the Plan pane. A second plan is rejected, and plan mode stays on.
 */
// TD-5109: the phone app is this UI in a WebView, so the gauge must stay in
// the title bar at a phone's width, whole and on screen, with its popover.
test("shows the context gauge on a phone's width", async () => {
	await page.setViewportSize({ width: 375, height: 812 });
	const gauge = page.locator("button[title='Context window']");
	await expect(gauge).toBeVisible();
	const box = await gauge.boundingBox();
	expect(box).not.toBeNull();
	expect(box!.x).toBeGreaterThanOrEqual(0);
	expect(box!.x + box!.width).toBeLessThanOrEqual(375);
	await gauge.click();
	const popover = page.getByRole("group", { name: "Context window" });
	await expect(popover).toBeVisible();
	await expect(popover).toContainText(/% *of the .* window/);
	const pop = await popover.boundingBox();
	expect(pop).not.toBeNull();
	expect(pop!.x).toBeGreaterThanOrEqual(0);
	expect(pop!.x + pop!.width).toBeLessThanOrEqual(375);
	await page.keyboard.press("Escape");
	await page.setViewportSize({ width: 1280, height: 800 });
});

// TD-5171: on a phone's width an open panel fills the screen alone; the
// sessions list or the activity pane never shares it with the chat.
test("shows one panel at a time on a phone's width", async () => {
	await page.setViewportSize({ width: 375, height: 812 });
	const chat = page.locator(".pane-chat");
	const rail = page.locator(".rail");
	const activity = page.locator(".pane-activity");
	const sessionsBtn = page.getByRole("button", { name: "Show sessions" });
	const activityBtn = page.getByRole("button", { name: /activity pane/ });
	const width = async (l: typeof chat) => (await l.boundingBox())?.width ?? 0;

	await expect(chat).toBeVisible();
	await expect(rail).toBeHidden();
	await expect(activity).toBeHidden();

	await sessionsBtn.click();
	await expect(rail).toBeVisible();
	await expect(chat).toBeHidden();
	expect(await width(rail)).toBeGreaterThan(360);

	await activityBtn.click();
	await expect(activity).toBeVisible();
	await expect(rail).toBeHidden();
	await expect(chat).toBeHidden();
	expect(await width(activity)).toBeGreaterThan(360);

	await sessionsBtn.click();
	await expect(activity).toBeHidden();
	await expect(rail).toBeVisible();
	await sessionsBtn.click();
	await expect(rail).toBeHidden();
	await expect(chat).toBeVisible();
	expect(await width(chat)).toBeGreaterThan(360);
	await page.setViewportSize({ width: 1280, height: 800 });
});

test("plans read-only and reviews the plan on a phone's width", async () => {
	await page.setViewportSize({ width: 375, height: 812 });
	const bar = page.getByRole("group", { name: "Model" });
	const chip = bar.getByRole("button", { name: "Plan", exact: true });
	const composer = page.getByRole("textbox", { name: "Message composer" });
	const send = page.getByRole("button", { name: "Send message" });
	const card = page.getByRole("article", { name: "The agent's plan" });
	await expect(chip).toBeVisible();
	await expect(chip).toHaveAttribute("aria-pressed", "false");

	// `/plan` alone toggles, and never reaches the model.
	await composer.fill("/plan");
	await send.click();
	await expect(chip).toHaveAttribute("aria-pressed", "true");
	await composer.fill("Add a greeting");
	await send.click();
	await expect(card).toBeVisible();
	await expect(card).toContainText("Call it from main.");
	await snap("plan-review", card);

	await card.getByRole("button", { name: "Edit plan" }).click();
	const editor = card.getByRole("textbox", { name: "Edit the plan" });
	await expect(editor).toHaveValue(info.plan);
	await editor.fill(`${info.plan}\n3. Keep it small.`);
	await snap("plan-review:editing", card);
	await card.getByRole("button", { name: "Show plan" }).click();
	await expect(card).toContainText("Keep it small.");
	await card.getByRole("textbox", { name: "Note for the agent" }).fill("Looks good");
	// "Approve plan" is this button before an edit; its label says which is sent.
	await card.getByRole("button", { name: "Approve edited plan" }).click();
	await expect(card).toHaveCount(0);
	await expect(chip).toHaveAttribute("aria-pressed", "false");

	// `/plan <task>` plans that task; Reject keeps plan mode on.
	await composer.fill("/plan Add a farewell");
	await sendAfterTurn(send);
	await expect(card).toBeVisible();
	await expect(chip).toHaveAttribute("aria-pressed", "true");
	await card.getByRole("textbox", { name: "Note for the agent" }).fill("Not yet");
	await card.getByRole("button", { name: "Reject plan" }).click();
	await expect(card).toHaveCount(0);
	await expect(chip).toHaveAttribute("aria-pressed", "true");
	await composer.fill("/plan off");
	await sendAfterTurn(send);
	await expect(chip).toHaveAttribute("aria-pressed", "false");

	await page.setViewportSize({ width: 1280, height: 800 });
	const more = page
		.getByRole("tablist", { name: "Right pane views" })
		.locator("button[aria-haspopup='menu']");
	await more.click();
	await page.getByRole("menuitemradio", { name: "Plan", exact: true }).click();
	const pinned = page.getByRole("region", { name: "Approved plan" });
	await expect(pinned).toContainText("Keep it small.");
	await page.getByRole("tab", { name: "Activity" }).click();
});

test("visits every right-pane view", async () => {
	for (const tab of ["Activity", "Files", "Work"]) {
		await page.getByRole("tab", { name: tab }).click();
		await expect(page.getByRole("tab", { name: tab })).toHaveAttribute("aria-selected", "true");
	}
	const more = page
		.getByRole("tablist", { name: "Right pane views" })
		.locator("button[aria-haspopup='menu']");
	await more.click();
	const menu = page.getByRole("menu", { name: "More views" });
	await expect(menu).toBeVisible();
	await snap("more-views", menu);
	const items = ["Stack", "Usage", "Preview", "Plan", "Hooks"];
	if ((await page.getByRole("menuitemradio", { name: "Screen", exact: true }).count()) > 0) {
		items.splice(2, 0, "Screen");
	}
	for (const item of items) {
		if (!(await menu.isVisible())) await more.click();
		await page.getByRole("menuitemradio", { name: item, exact: true }).click();
		await expect(more).toContainText(item);
	}
});

test("visits every rail surface", async () => {
	const surfaces = page.getByRole("navigation", { name: "Surfaces" });
	await snap("surfaces", surfaces);
	for (const name of ["Projects", "Artifacts", "Scheduled"]) {
		await surfaces.getByRole("button", { name, exact: true }).click();
		await expect(
			surfaces.getByRole("button", { name: `${name} — you are here` }),
		).toBeVisible();
	}
	await snap("scheduled-list", page.getByRole("region", { name: "Scheduled" }));
	await snap("scheduled-form", page.getByRole("region", { name: "New scheduled job" }));
	// TD-5586: a new job asks until the person says otherwise.
	const permissions = page.getByRole("combobox", { name: /^Permissions/ });
	await expect(permissions).toHaveValue("ask");
	await permissions.selectOption({ label: "Work freely" });
	await expect(permissions).toHaveValue("free");
	await permissions.selectOption({ label: "Ask me" });
	// TD-5440: the Code surface; its region is read-only.
	await surfaces.getByRole("button", { name: "Code", exact: true }).click();
	await expect(surfaces.getByRole("button", { name: "Code — you are here" })).toBeVisible();
	await snap("code", page.getByRole("region", { name: "Code" }).last());
	await surfaces.getByRole("button", { name: "Home", exact: true }).click();
	await expect(surfaces.getByRole("button", { name: "Home — you are here" })).toBeVisible();
});

test("opens doctor and the decision ledger", async () => {
	await page.getByRole("button", { name: "Run doctor diagnostics" }).click();
	const doctor = page.getByRole("dialog", { name: "Doctor" });
	await expect(doctor.getByRole("button", { name: "Re-run" })).toBeEnabled();
	await snap("doctor", doctor);
	await page.keyboard.press("Escape");
	await expect(doctor).toHaveCount(0);

	await page.getByRole("button", { name: "Open decisions ledger" }).click();
	const decisions = page.getByRole("dialog", { name: "Decisions" });
	await expect(decisions).toBeVisible();
	await snap("decisions", decisions);
	await page.keyboard.press("Escape");
	await expect(decisions).toHaveCount(0);
});

test("walks every settings section and its enabled controls", async () => {
	test.setTimeout(120_000);
	await page.getByRole("button", { name: /Open settings/ }).click();
	const dialog = page.getByRole("dialog", { name: "Settings" });
	await expect(dialog).toBeVisible();
	await snap("settings-nav", dialog.getByRole("navigation", { name: "Settings sections" }));
	const sections = [
		"Appearance",
		"Phones and devices",
		"Computers",
		"Computer use",
		"Engine",
		"Model",
		"Budget",
		"Policy",
		"MCP servers",
		"API keys",
		"Email",
		"GitHub",
		"About",
	];
	for (const section of sections) {
		await dialog.getByRole("button", { name: section, exact: true }).click();
		await expect(dialog.getByRole("heading", { name: section, exact: true })).toBeVisible();
		if (section === "Budget") {
			// Saving a number is what puts "of $…" on the title bar.
			await dialog.getByRole("textbox", { name: "Spend" }).fill("5");
			await dialog.getByRole("button", { name: "Save", exact: true }).click();
			await expect(dialog.getByRole("button", { name: "Clear", exact: true })).toBeVisible();
			await expect(page.getByText(/^of \$5/)).toBeVisible();
		}
		if (section === "GitHub") {
			await expect(dialog.getByText("GitHub is off until configured.")).toBeVisible();
		}
		if (section === "MCP servers") await addWalkServer(dialog);
		const content = dialog.locator(".content");
		await snap(`settings:${section}`, content);
		if (section === "MCP servers") await saveWalkSecret(dialog);
		// Before `exercise`: its "Add a model" click reopens Settings elsewhere.
		if (section === "Model") await walkModelCatalog(dialog);
		await exercise(page, content);
		// It has pressed every look, and the last one would stay (TD-5567). The
		// census has the names as Classic writes them. The last button of the
		// page, "Set the server", has led to Configuration, so go back first.
		if (section === "Appearance") {
			await dialog.getByRole("button", { name: section, exact: true }).click();
			await dialog.getByRole("radio", { name: "Classic" }).click();
		}
		if (section === "MCP servers") await removeWalkServer(dialog);
		await expect(dialog).toBeVisible();
	}
	await page.keyboard.press("Escape");
	await expect(dialog).toHaveCount(0);
});

/**
 * TD-5158: the walk daemon seeds one archived session a restart left with
 * two messages held. Archived, the window never bound it, so the walk above
 * ran as before. Unarchived and opened, it shows the held strip: Remove
 * drops one unsent, Send hands the other to the daemon as a turn.
 */
test("sends and removes messages a restart left held", async () => {
	await page.getByRole("button", { name: "Show archived sessions" }).click();
	await page.getByRole("button", { name: /^Actions for session Held through a restart/ }).click();
	await page
		.getByRole("group", { name: /^Actions for session Held through a restart/ })
		.getByRole("button", { name: "Unarchive" })
		.click();
	await page.getByRole("button", { name: "Back to the session list" }).click();
	await page.locator(`[data-rail-row="${info.held_session}"]`).click();

	const chat = page.getByRole("region", { name: "Chat pane" });
	const strip = chat.getByRole("list", { name: "Held messages" });
	const [first, second] = info.held;
	await expect(strip.getByRole("listitem")).toHaveCount(2);
	await snap("held", strip);

	await strip
		.getByRole("listitem")
		.filter({ hasText: second })
		.getByRole("button", { name: "Remove held message" })
		.click();
	await expect(strip.getByRole("listitem")).toHaveCount(1);
	await strip.getByRole("button", { name: "Send held message" }).click();
	await expect(strip).toHaveCount(0);
	await expect(chat.getByText(first, { exact: true })).toBeVisible();
	await expect(chat.getByText(info.reply)).toBeVisible();
	await expect(chat.getByText(second, { exact: true })).toHaveCount(0);
});

/**
 * TD-5122: the held session also kept the task list its agent made. The
 * strip above the composer shows it, on a phone's width too, where the
 * chat is the only pane; the Plan pane shows the whole list.
 */
test("shows the agent's task list in the chat and the Plan pane", async () => {
	const chat = page.getByRole("region", { name: "Chat pane" });
	const strip = chat.getByRole("region", { name: "Task progress" });
	await expect(strip).toContainText("Tasks · 1 of 3 done");
	await expect(strip).toContainText(info.tasks[1]);
	await snap("tasks", strip);

	const toggle = strip.getByRole("button", { name: "Task list" });
	await toggle.click();
	await expect(toggle).toHaveAttribute("aria-expanded", "true");
	await expect(strip.getByRole("listitem")).toHaveCount(info.tasks.length);
	await toggle.click();
	await expect(strip.getByRole("listitem")).toHaveCount(0);

	const more = page
		.getByRole("tablist", { name: "Right pane views" })
		.locator("button[aria-haspopup='menu']");
	await more.click();
	await page.getByRole("menuitemradio", { name: "Plan", exact: true }).click();
	const plan = page.getByRole("region", { name: "Task list" });
	await expect(plan).toContainText("Tasks · 1 of 3 done");
	await expect(plan.getByRole("listitem")).toHaveCount(info.tasks.length);
	for (const task of info.tasks) await expect(plan).toContainText(task);

	await page.setViewportSize({ width: 375, height: 812 });
	await expect(plan).toBeHidden();
	await expect(strip).toBeVisible();
	await expect(strip).toContainText(info.tasks[1]);
	await page.setViewportSize({ width: 1280, height: 800 });
	await expect(plan).toBeVisible();
});

/**
 * TD-5124: the held session's reply carries a done-check that could not run
 * (the command was declined). It shows open on the reply, so the reason is
 * on screen; its toggle folds and unfolds it, at a phone's width too.
 */
test("shows a done-check on the reply and folds it", async () => {
	const chat = page.getByRole("region", { name: "Chat pane" });
	const fold = chat.getByRole("group", { name: "Done-check" });
	const toggle = fold.getByRole("button", { name: "Done-check could not run" });
	await expect(toggle).toHaveAttribute("aria-expanded", "true");
	await expect(fold).toContainText(info.check);
	await expect(fold).toContainText("The user declined this command.");
	await snap("done-check", fold);

	await toggle.click();
	await expect(toggle).toHaveAttribute("aria-expanded", "false");
	await expect(fold).not.toContainText("The user declined this command.");

	await page.setViewportSize({ width: 375, height: 812 });
	await expect(toggle).toBeVisible();
	await toggle.click();
	await expect(fold).toContainText(info.check);
	await page.setViewportSize({ width: 1280, height: 800 });
});

/**
 * TD-5126: the walk's workspace is a git repository, so the chat the first
 * test opened works in its own worktree and its rail row shows the branch.
 * The mock reply changed no file, so Close worktree removes it in one step
 * and the row goes back to the main checkout.
 */
test("closes a chat's unchanged git worktree from the rail", async () => {
	const row = page.locator("[data-rail-row]").filter({ hasText: "Say hello" });
	const branch = row.getByText(/^tst\/wt\/[0-9a-f]{8}$/);
	await expect(branch).toBeVisible();
	await page.getByRole("button", { name: /^Actions for session Say hello/ }).click();
	await page
		.getByRole("group", { name: /^Actions for session Say hello/ })
		.getByRole("button", { name: "Close worktree…" })
		.click();
	await expect(branch).toHaveCount(0);
	await expect(row).toBeVisible();
});

test("runs the command palette actions that stay in this window", async () => {
	await openPalette(page);
	const palette = page.getByRole("dialog", { name: "Command palette" });
	await snap("palette", palette);
	await page.keyboard.press("Escape");

	for (const title of [
		"Open decisions",
		"Run doctor",
		"Open stack",
		"Open work",
		"Open preview",
		"Open plan",
		"Open settings",
		"Toggle theme",
		"Retro look",
		"Classic look",
		"Modern look",
		"Toggle background",
		"Stop computer use",
		"Resume computer use",
		"Toggle Design mode",
		"Check for updates",
		"New window",
		"Quit TST Desk",
	]) {
		await runCommand(page, title);
		await expect(page.getByRole("dialog", { name: "Command palette" })).toHaveCount(0);
		await page.keyboard.press("Escape");
	}
	await expect(page.getByRole("textbox", { name: "Filter sessions" })).toBeVisible();
	if (process.env.E2E_UPDATE_CENSUS === "1") writeCensus(census);
	else expect(census).toEqual(readCensus());
});

/** A listed server shows its keychain controls (TD-5110). `true` fails the
 *  handshake at once, which is all the row needs. */
async function addWalkServer(dialog: Locator): Promise<void> {
	await dialog.getByPlaceholder("example", { exact: true }).fill("walk");
	await dialog.getByPlaceholder("npx", { exact: true }).fill("true");
	await dialog.getByRole("button", { name: "Add server", exact: true }).click();
	await expect(dialog.getByText("walk", { exact: true })).toBeVisible();
}

/** The token goes to the keychain and is never shown again (TD-5110). */
async function saveWalkSecret(dialog: Locator): Promise<void> {
	const token = "walk-token-5110-Zx8q";
	await dialog.getByText("Add key / token", { exact: true }).click();
	const value = dialog.getByPlaceholder("Paste token", { exact: true });
	await expect(value).toHaveAttribute("type", "password");
	await dialog.getByPlaceholder("GITHUB_TOKEN", { exact: true }).fill("WALK_TOKEN");
	await value.fill(token);
	await dialog.getByRole("button", { name: "Save to keychain", exact: true }).click();
	await expect(dialog.getByText("env WALK_TOKEN · in the keychain")).toBeVisible();
	await expect(value).toHaveValue("");
	expect(await page.content()).not.toContain(token);
	await dialog.getByRole("button", { name: "Remove WALK_TOKEN from walk", exact: true }).click();
	await confirmRow(dialog, "Remove WALK_TOKEN from walk?");
	await expect(dialog.getByText("env WALK_TOKEN")).toHaveCount(0);
}

/** Send stands where Stop stood while the turn ran: a press for Stop on its way
 *  there sends nothing for the time of a double press (TD-5611). */
async function sendAfterTurn(send: Locator): Promise<void> {
	await expect(send).toBeVisible();
	await page.waitForTimeout(550);
	await send.click();
}

/** A destructive row action asks first and arms after 400 ms (INTERACT-12). */
async function confirmRow(root: Locator, question: string): Promise<void> {
	const group = root.getByRole("group", { name: question });
	await expect(group).toBeVisible();
	await page.waitForTimeout(450);
	await group.getByRole("button", { name: "Remove", exact: true }).click();
}

async function removeWalkServer(dialog: Locator): Promise<void> {
	await dialog.getByRole("button", { name: "Remove the MCP server walk", exact: true }).click();
	await confirmRow(dialog, "Remove the MCP server walk?");
	await expect(dialog.getByText("walk", { exact: true })).toHaveCount(0);
}

/**
 * "Your models" (TD-5237): copy the first model, give the copy a name, and
 * remove it, so the catalog ends as it began. `exercise` leaves these rows
 * alone (CATALOG_ROW): a blind click on Duplicate would add a row per run.
 */
async function walkModelCatalog(dialog: Locator): Promise<void> {
	const list = dialog.getByRole("list", { name: "Your models" });
	const before = await list.getByRole("listitem").count();
	expect(before).toBeGreaterThan(0);
	await list.getByRole("button", { name: /^Duplicate / }).first().click();
	await expect(list.getByRole("listitem")).toHaveCount(before + 1);

	// Rows are in key order, and a key never changes, so the copy keeps its
	// place through the rename. Find it by a button: its text runs on into them.
	const rows = list.getByRole("listitem");
	let at = -1;
	for (let i = 0; i <= before; i++) {
		if ((await rows.nth(i).getByRole("button", { name: /^Duplicate .+ copy$/ }).count()) === 1) at = i;
	}
	expect(at).toBeGreaterThanOrEqual(0);
	const row = rows.nth(at);
	await row.getByRole("button", { name: /^Rename / }).click();
	await row.getByRole("textbox", { name: /^New name for / }).fill("Walk copy");
	await row.getByRole("button", { name: /^Cancel renaming / }).click();
	await row.getByRole("button", { name: /^Rename / }).click();
	await row.getByRole("textbox", { name: /^New name for / }).fill("Walk model");
	await row.getByRole("button", { name: /^Save name for / }).click();

	await expect(row.getByRole("button", { name: "Remove Walk model", exact: true })).toBeVisible();
	await row.getByRole("button", { name: "Remove Walk model", exact: true }).click();
	await row.getByRole("button", { name: "Keep Walk model", exact: true }).click();
	await row.getByRole("button", { name: "Remove Walk model", exact: true }).click();
	await row.getByRole("button", { name: "Yes, remove Walk model", exact: true }).click();
	await expect(list.getByRole("listitem")).toHaveCount(before);
	await expect(dialog.getByRole("alert")).toHaveCount(0);
}

const CATALOG_ROW = /^(Duplicate|Rename|Remove) .+$/;

// "Add Grok to models" (TD-5258) is held where the Grok CLI is not
// installed, which is CI, and live on a developer's machine that has it. A
// click there would add an entry the Model section's census does not expect,
// so the walk leaves it alone; grok-on-picker.test.ts presses it.
const GROK_ADD = /^Add Grok to models$/;

// A phone permission (TD-5279) is switched on through its disclosure. The
// walk must not open one and then press whatever button comes next: that
// could be "Turn on". phone-permissions.test.ts presses each choice.
const PHONE_PERMISSION = /^Turn (on|off): .+$/;

const SKIP_CLICK =
	/^(Close|Sign in with Microsoft|Sign in with Google|Connect GitHub|Disconnect|Send test email|Delete|Remove|Forget|Copy code|Open browser|Try again|How models work)$/;

async function exercise(page: Page, content: Locator): Promise<void> {
	const buttons = content.locator("button");
	const count = await buttons.count();
	for (let i = 0; i < count; i++) {
		const button = buttons.nth(i);
		if (!(await button.isVisible()) || !(await button.isEnabled())) continue;
		const name = ((await button.getAttribute("aria-label")) || (await button.innerText()))
			.replace(/\s+/g, " ")
			.trim();
		if (
			name === "" ||
			SKIP_CLICK.test(name) ||
			CATALOG_ROW.test(name) ||
			GROK_ADD.test(name) ||
			PHONE_PERMISSION.test(name)
		)
			continue;
		await dismissExtraDialogs(page);
		await button.click({ timeout: 5_000 });
		await dismissExtraDialogs(page);
	}
}

/** Settings clicks can open a pane on top. Put Settings back in front. */
async function dismissExtraDialogs(page: Page): Promise<void> {
	for (const name of ["Computer use permissions", "Pair a phone"]) {
		const dialog = page.getByRole("dialog", { name });
		if (await dialog.isVisible()) {
			// "Close" after an error; "Cancel" while a pairing code is showing
			// (a machine on a tailnet gets a real code).
			await dialog.getByRole("button", { name: /^(Close|Cancel)$/ }).click();
			await expect(dialog).toBeHidden();
		}
	}
	// "Add a model" (TD-5172) swaps Settings for the walkthrough.
	const wizard = page.getByRole("dialog", { name: "First-run setup" });
	if (await wizard.isVisible()) {
		await expect(wizard.getByRole("heading", { name: "Add a model" })).toBeVisible();
		await wizard.click({ position: { x: 4, y: 4 } });
		await expect(wizard).toBeHidden();
	}
	if ((await page.getByRole("dialog", { name: "Settings" }).count()) === 0) {
		await page.getByRole("button", { name: /Open settings/ }).click();
	}
}
