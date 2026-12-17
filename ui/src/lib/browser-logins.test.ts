// @vitest-environment jsdom
//
// TD-5472: Settings imports a password export, lists the saved logins and
// removes one, and offers to delete the export file, which holds passwords in
// plain text. The window never shows or keeps a password: the daemon sends
// sites and usernames, and even a reply that wrongly carried one is dropped.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const mocks = vi.hoisted(() => ({
	sent: [] as Array<Record<string, unknown>>,
	connected: true,
	picked: null as string | string[] | null,
	pickerOptions: [] as unknown[],
}));

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	onEvent: () => () => {},
	sendToDaemon: (msg: Record<string, unknown>) => {
		if (!mocks.connected) return false;
		mocks.sent.push(msg);
		return true;
	},
}));
vi.mock("@tauri-apps/plugin-dialog", () => ({
	open: async (options: unknown) => {
		mocks.pickerOptions.push(options);
		return mocks.picked;
	},
}));

import SettingsBrowserLogins from "./components/SettingsBrowserLogins.svelte";
import {
	browserLogins,
	chooseExportFile,
	deleteExportFile,
	keepExportFile,
	reduceBrowserLogins,
	removeBrowserLogin,
	resetBrowserLogins,
} from "./browser-logins.svelte.js";
import type { DaemonEventUnion } from "./protocol";

const SECRET = "hunter2-very-secret";
const EXPORT = "/Users/me/Downloads/Chrome Passwords.csv";

function logins(over: Record<string, unknown> = {}): DaemonEventUnion {
	return {
		type: "browser_logins",
		seq: 0,
		logins: [
			{ site: "google.com", url: "https://accounts.google.com/", username: "me@example.com" },
			{ site: "github.com", url: "https://github.com/login", username: "octo" },
		],
		...over,
	} as DaemonEventUnion;
}

function deleted(ok: boolean, error?: string): DaemonEventUnion {
	return { type: "browser_import_file_deleted", seq: 0, path: EXPORT, ok, error } as DaemonEventUnion;
}

async function settle(): Promise<void> {
	await new Promise((resolve) => setTimeout(resolve, 0));
}

beforeEach(() => {
	resetBrowserLogins();
	mocks.sent.length = 0;
	mocks.connected = true;
	mocks.picked = null;
	mocks.pickerOptions.length = 0;
});

describe("the store", () => {
	it("keeps the site, address and username of each login, and nothing else", () => {
		reduceBrowserLogins(
			logins({ logins: [{ site: "google.com", url: "https://g.test/", username: "me", password: SECRET }] }),
		);
		expect(browserLogins.logins).toEqual([{ site: "google.com", url: "https://g.test/", username: "me" }]);
		expect(JSON.stringify(browserLogins)).not.toContain(SECRET);
	});

	it("imports the picked .csv through the daemon", async () => {
		mocks.picked = EXPORT;
		await chooseExportFile();
		expect(mocks.sent).toEqual([{ type: "browser_logins_import", path: EXPORT }]);
		expect(browserLogins.importing).toBe(true);
		expect(mocks.pickerOptions[0]).toMatchObject({
			multiple: false,
			directory: false,
			filters: [{ extensions: ["csv"] }],
		});
	});

	it("sends nothing when the picker is cancelled", async () => {
		await chooseExportFile();
		expect(mocks.sent).toEqual([]);
	});

	it("after an import, counts it and offers to delete the export file", () => {
		reduceBrowserLogins(logins({ imported: 2, skipped: 1, import_path: EXPORT }));
		expect(browserLogins.importing).toBe(false);
		expect(browserLogins.result).toEqual({ imported: 2, skipped: 1 });
		expect(browserLogins.exportPath).toBe(EXPORT);
	});

	it("does not offer to delete a file the import could not read", () => {
		reduceBrowserLogins(logins({ imported: 0, skipped: 0, import_path: EXPORT, error: "No password column." }));
		expect(browserLogins.exportPath).toBeNull();
		expect(browserLogins.error).toBe("No password column.");
	});

	it("deletes the export file it offered, and the offer goes once it is gone", () => {
		reduceBrowserLogins(logins({ imported: 2, import_path: EXPORT }));
		deleteExportFile();
		expect(mocks.sent).toEqual([{ type: "browser_import_file_delete", path: EXPORT }]);
		reduceBrowserLogins(deleted(true));
		expect(browserLogins.exportPath).toBeNull();
		expect(browserLogins.deleted).toEqual({ ok: true, error: null });
	});

	it("keeps the offer when the delete failed, and says why", () => {
		reduceBrowserLogins(logins({ imported: 2, import_path: EXPORT }));
		reduceBrowserLogins(deleted(false, "The file is gone."));
		expect(browserLogins.exportPath).toBe(EXPORT);
		expect(browserLogins.deleted).toEqual({ ok: false, error: "The file is gone." });
	});

	it("Keep it drops the offer and sends nothing", () => {
		reduceBrowserLogins(logins({ imported: 2, import_path: EXPORT }));
		keepExportFile();
		expect(browserLogins.exportPath).toBeNull();
		expect(mocks.sent).toEqual([]);
	});

	it("removes one login by site and username", () => {
		removeBrowserLogin({ site: "github.com", url: "https://github.com/login", username: "octo" });
		expect(mocks.sent).toEqual([{ type: "browser_login_remove", site: "github.com", username: "octo" }]);
	});

	it("shows a refusal of its own requests, and ignores other errors", () => {
		reduceBrowserLogins({
			type: "error",
			seq: 0,
			code: "read_only",
			message: "Saved logins can't change in read-only mode.",
			in_reply_to: "browser_logins_import",
		} as DaemonEventUnion);
		expect(browserLogins.error).toBe("Saved logins can't change in read-only mode.");
		resetBrowserLogins();
		reduceBrowserLogins({ type: "error", seq: 0, code: "x", message: "Other.", in_reply_to: "save_job" } as DaemonEventUnion);
		expect(browserLogins.error).toBeNull();
	});

	it("says so when nothing could be sent", async () => {
		mocks.connected = false;
		mocks.picked = EXPORT;
		await chooseExportFile();
		expect(browserLogins.importing).toBe(false);
		expect(browserLogins.error).toContain("isn't connected");
	});
});

describe("the Settings section", () => {
	let app: ReturnType<typeof mount> | null = null;
	let target: HTMLElement;

	beforeEach(() => {
		target = document.createElement("div");
		document.body.append(target);
	});

	afterEach(() => {
		if (app) unmount(app);
		app = null;
		target.remove();
	});

	function show(canManage = true): void {
		app = mount(SettingsBrowserLogins, { target, props: { canManage } });
		flushSync();
	}

	function button(text: string): HTMLButtonElement {
		const found = [...target.querySelectorAll("button")].find((b) => b.textContent?.trim() === text);
		expect(found, `button "${text}"`).toBeDefined();
		return found!;
	}

	it("asks for the list when it opens, and lists site and username", () => {
		show();
		expect(mocks.sent).toEqual([{ type: "browser_logins_list" }]);
		reduceBrowserLogins(logins());
		flushSync();
		const rows = [...target.querySelectorAll("li")].map((li) => li.textContent?.replace(/\s+/g, " ").trim());
		expect(rows).toEqual(["google.com me@example.com Remove", "github.com octo Remove"]);
	});

	it("never puts a password on the page, even one a reply wrongly carried", () => {
		show();
		reduceBrowserLogins(
			logins({ logins: [{ site: "google.com", url: "https://g.test/", username: "me", password: SECRET }] }),
		);
		flushSync();
		expect(target.innerHTML).not.toContain(SECRET);
	});

	it("says there are none once the daemon has answered with none", () => {
		show();
		expect(target.textContent).not.toContain("No saved logins yet.");
		reduceBrowserLogins(logins({ logins: [] }));
		flushSync();
		expect(target.textContent).toContain("No saved logins yet.");
	});

	it("after an import, offers to delete the export file because it holds passwords in plain text", async () => {
		show();
		mocks.picked = EXPORT;
		button("Import…").click();
		await settle();
		flushSync();
		expect(button("Importing…").disabled).toBe(true);
		reduceBrowserLogins(logins({ imported: 2, skipped: 1, import_path: EXPORT }));
		flushSync();
		expect(target.textContent).toContain("Imported 2 logins, skipped 1 row with no address or password.");
		const offer = target.querySelector('[aria-label="Delete the export file"]')!;
		expect(offer.textContent).toContain("Chrome Passwords.csv");
		expect(offer.textContent).toContain("It holds your passwords in plain text.");
		button("Delete the file").click();
		expect(mocks.sent.at(-1)).toEqual({ type: "browser_import_file_delete", path: EXPORT });
		reduceBrowserLogins(deleted(true));
		flushSync();
		expect(target.querySelector('[aria-label="Delete the export file"]')).toBeNull();
		expect(target.textContent).toContain("The export file is deleted.");
	});

	it("Remove asks first, then removes that login", () => {
		vi.useFakeTimers();
		try {
			show();
			reduceBrowserLogins(logins());
			flushSync();
			target.querySelector<HTMLButtonElement>('[aria-label="Remove the login for octo on github.com"]')!.click();
			flushSync();
			expect(target.textContent).toContain("Remove the saved login for octo on github.com?");
			expect(mocks.sent.some((m) => m.type === "browser_login_remove")).toBe(false);
			vi.advanceTimersByTime(1000);
			flushSync();
			// The confirming button sits in the question's group, beside Cancel.
			const confirm = target.querySelector<HTMLButtonElement>(
				'[role="group"][aria-label="Remove the saved login for octo on github.com?"] button',
			)!;
			confirm.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
			confirm.dispatchEvent(new MouseEvent("click", { bubbles: true, detail: 1 }));
			expect(mocks.sent.at(-1)).toEqual({ type: "browser_login_remove", site: "github.com", username: "octo" });
		} finally {
			vi.useRealTimers();
		}
	});

	it("off the computer, says where to manage them and asks for nothing", () => {
		show(false);
		expect(target.textContent).toContain("Manage browser logins from Settings on the computer.");
		expect(mocks.sent).toEqual([]);
	});
});
