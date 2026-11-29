// @vitest-environment jsdom
// UPGRADE-02 (TD-5399): the backup choice shows the size and room the daemon
// reports before the person confirms, and says when to restart.

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import DataBackupPanel from "./components/DataBackupPanel.svelte";
import { dataBackup, reduceDataBackup, resetDataBackup } from "./data-backup.svelte";
import type { DaemonEventUnion } from "./protocol";

let target: HTMLElement;
let app: ReturnType<typeof mount> | null = null;

beforeEach(() => {
	resetDataBackup();
	target = document.createElement("div");
	document.body.append(target);
});

afterEach(() => {
	if (app !== null) unmount(app);
	app = null;
	target.remove();
});

function event(e: object): void {
	reduceDataBackup(e as DaemonEventUnion);
	flushSync();
}

describe("continue with a backup", () => {
	it("is hidden while the data is this version's", () => {
		app = mount(DataBackupPanel, { target });
		flushSync();
		expect(target.textContent).toBe("");
	});

	it("shows the size and the room before the person confirms", () => {
		app = mount(DataBackupPanel, { target });
		event({ type: "setup_state", data_written_by: "0.9.0" });
		expect(target.textContent).toContain("written by TST Desk 0.9.0");
		event({
			type: "data_backup_plan",
			seq: 1,
			target: "/home/me/tst-desk.backup-0.9.0-20261129",
			files: 1234,
			size_bytes: 52_428_800,
			free_bytes: 10_737_418_240,
			enough_space: true,
			written_by: "0.9.0",
		});
		expect(target.textContent).toContain("The copy is 50.0 MB in 1,234 files");
		expect(target.textContent).toContain("10.0 GB is free there");
		expect(target.querySelector("button")?.textContent).toContain("Back up 50.0 MB and continue");
	});

	it("offers nothing to confirm without room", () => {
		app = mount(DataBackupPanel, { target });
		event({ type: "setup_state", data_written_by: "0.9.0" });
		event({
			type: "data_backup_plan", seq: 1, target: "/t", files: 2, size_bytes: 2000,
			free_bytes: 10, enough_space: false, written_by: "0.9.0",
		});
		expect(target.textContent).toContain("Not enough free space");
		expect(target.querySelector("button")).toBeNull();
	});

	it("says to restart once the copy is verified", () => {
		app = mount(DataBackupPanel, { target });
		event({ type: "setup_state", data_written_by: "0.9.0" });
		event({ type: "data_backup_done", seq: 1, ok: true, target: "/t", files: 3, size_bytes: 3000 });
		expect(target.textContent).toContain("Restart TST Desk to carry on");
		expect(dataBackup.busy).toBe(false);
	});
});
