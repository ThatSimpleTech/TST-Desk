// The computer's own dialog for a folder. Only the window on the computer has
// one: a phone says where a folder is opened (TD-5575).

import { notify } from "./notifications.svelte.js";
import { isTauri } from "./open-file";
import { firstFolderCopy } from "./projects";

/** The folder that was chosen; null when none was. */
export async function pickFolder(): Promise<string | null> {
	if (!isTauri()) {
		notify("folder:elsewhere", {
			severity: "toast",
			title: "No folder is open yet",
			body: firstFolderCopy("home", false),
		});
		return null;
	}
	const { open } = await import("@tauri-apps/plugin-dialog");
	const chosen = await open({ directory: true, multiple: false });
	return typeof chosen === "string" ? chosen : null;
}
