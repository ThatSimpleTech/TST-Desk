// Saved logins for TST Desk's browser, in Settings (TD-5472).
//
// The daemon keeps each login in the OS keychain and answers with sites and
// usernames only. Nothing here has a password field, and rows are copied
// field by field, so a password could not be held here even if one were sent
// (prime directive 2). The export file is read by the daemon from its path;
// the window never opens it.

import { sendToDaemon } from "./connection-status.svelte.js";
import type { BrowserLoginRow, DaemonEventUnion } from "./protocol";

export const browserLogins = $state({
	logins: [] as BrowserLoginRow[],
	/** The daemon has answered once, so an empty list means none saved. */
	loaded: false,
	importing: false,
	/** The last import's counts. */
	result: null as { imported: number; skipped: number } | null,
	/** The export file just imported. Settings offers to delete it, since it
	 *  holds passwords in plain text, until the person answers. */
	exportPath: null as string | null,
	/** What happened when the person asked to delete it. */
	deleted: null as { ok: boolean; error: string | null } | null,
	error: null as string | null,
});

/** The verbs this section sends; a refusal of one names it in `in_reply_to`. */
const VERBS: ReadonlySet<string> = new Set([
	"browser_logins_list",
	"browser_logins_import",
	"browser_login_remove",
	"browser_import_file_delete",
]);

const NOT_SENT = "TST Desk isn't connected, so nothing was sent.";

function rows(logins: readonly BrowserLoginRow[]): BrowserLoginRow[] {
	return logins.map(({ site, url, username }) => ({ site, url, username }));
}

/** True when *event* is a refusal that this panel now shows. */
export function reduceBrowserLogins(event: DaemonEventUnion): boolean {
	if (event.type === "browser_logins") {
		browserLogins.logins = rows(event.logins);
		browserLogins.loaded = true;
		browserLogins.importing = false;
		browserLogins.error = event.error || null;
		if (typeof event.imported === "number") {
			browserLogins.result = { imported: event.imported, skipped: event.skipped ?? 0 };
		}
		if (!event.error && event.import_path) browserLogins.exportPath = event.import_path;
	} else if (event.type === "browser_import_file_deleted") {
		browserLogins.deleted = { ok: event.ok, error: event.error || null };
		if (event.ok) browserLogins.exportPath = null;
	} else if (event.type === "error" && VERBS.has(event.in_reply_to ?? "")) {
		browserLogins.importing = false;
		browserLogins.error = event.message;
		return true;
	}
	return false;
}

export function loadBrowserLogins(): void {
	browserLogins.error = sendToDaemon({ type: "browser_logins_list" }) ? null : NOT_SENT;
}

export function importBrowserLogins(path: string): void {
	browserLogins.result = null;
	browserLogins.exportPath = null;
	browserLogins.deleted = null;
	browserLogins.importing = sendToDaemon({ type: "browser_logins_import", path });
	browserLogins.error = browserLogins.importing ? null : NOT_SENT;
}

/** Pick the export with the system's file picker, then import it. */
export async function chooseExportFile(): Promise<void> {
	let chosen: string | string[] | null;
	try {
		const { open } = await import("@tauri-apps/plugin-dialog");
		chosen = await open({
			directory: false,
			multiple: false,
			title: "Import browser logins",
			filters: [{ name: "Password export (CSV)", extensions: ["csv"] }],
		});
	} catch {
		browserLogins.error = "The file picker didn't open.";
		return;
	}
	if (typeof chosen === "string" && chosen !== "") importBrowserLogins(chosen);
}

export function removeBrowserLogin(login: BrowserLoginRow): void {
	const sent = sendToDaemon({ type: "browser_login_remove", site: login.site, username: login.username });
	browserLogins.error = sent ? null : NOT_SENT;
}

export function deleteExportFile(): void {
	const path = browserLogins.exportPath;
	if (path === null) return;
	browserLogins.deleted = null;
	browserLogins.error = sendToDaemon({ type: "browser_import_file_delete", path }) ? null : NOT_SENT;
}

/** The person chose to keep the export file. */
export function keepExportFile(): void {
	browserLogins.exportPath = null;
}

/** Reset for tests. */
export function resetBrowserLogins(): void {
	browserLogins.logins = [];
	browserLogins.loaded = false;
	browserLogins.importing = false;
	browserLogins.result = null;
	browserLogins.exportPath = null;
	browserLogins.deleted = null;
	browserLogins.error = null;
}
