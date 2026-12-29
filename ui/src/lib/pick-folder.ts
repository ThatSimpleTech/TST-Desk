// The computer's own dialog for a folder or a file. Only the window on the
// computer has one: a phone says where one is chosen (TD-5575, TD-5605).

import type { OpenDialogOptions } from "@tauri-apps/plugin-dialog";
import { notify } from "./notifications.svelte.js";
import { isTauri } from "./open-file";
import { firstFolderCopy } from "./projects";

/** What a phone says when the dialog is asked for. */
interface Elsewhere {
	title: string;
	body: string;
}

const NO_FOLDER_YET: Elsewhere = {
	title: "No folder is open yet",
	body: firstFolderCopy("home", false),
};

/** Where the path can be written into a field as well. */
const written = (what: string): Elsewhere => ({
	title: `A ${what} is picked on your computer`,
	body: `Write its path here, or do this in TST Desk on your computer.`,
});
export const FOLDER_FIELD = written("folder");
export const FILE_FIELD = written("file");
export const PINS_ELSEWHERE: Elsewhere = {
	title: "Pins are picked on your computer",
	body: "Pin a file or folder in TST Desk on your computer.",
};

/** The path that was chosen; null when none was. */
export async function pickPath(options: OpenDialogOptions, elsewhere: Elsewhere): Promise<string | null> {
	if (!isTauri()) {
		notify("folder:elsewhere", { severity: "toast", ...elsewhere });
		return null;
	}
	const { open } = await import("@tauri-apps/plugin-dialog");
	const chosen = await open({ ...options, multiple: false });
	return typeof chosen === "string" && chosen !== "" ? chosen : null;
}

/** The folder that was chosen; null when none was. */
export function pickFolder(): Promise<string | null> {
	return pickPath({ directory: true }, NO_FOLDER_YET);
}
