// Tests for the Charter column (TD-4002).

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";
import {
	charterEmptyCopy,
	charterLedeCopy,
	charterPayload,
	containerCopy,
	previewCharterYaml,
	shellMemoryCopy,
	startConfirmCopy,
} from "./charter";

const mocks = vi.hoisted(() => ({
	handler: null as ((e: DaemonEventUnion) => void) | null,
	sent: [] as ClientMessageUnion[],
}));

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handler = handler;
		return () => {
			mocks.handler = null;
		};
	},
	sendToDaemon: (msg: ClientMessageUnion) => {
		mocks.sent.push(msg);
		return true;
	},
}));

import {
	addListItem,
	charter,
	loadCharter,
	resetCharter,
	beginStart,
	cancelStart,
	confirmStart,
	saveCharter,
	setListItem,
	setObjective,
	setShellMemory,
	startCharter,
} from "./charter.svelte.js";

function emit(event: DaemonEventUnion): void {
	mocks.handler?.(event);
}

const sampleFields = {
	objective: "Ship the importer.",
	definition_of_done: ["tests pass"],
	source_of_truth: ["docs/spec.md"],
	boundary: {
		writable_paths: ["src/**"],
		allowed_commands: ["pytest"],
		network: "deny" as const,
	},
	caps: {
		spend_usd: 12,
		wall_clock_hours: 4,
		max_iterations: 80,
	},
	stop_conditions: ["any Class C decision"],
};

beforeEach(() => {
	mocks.sent.length = 0;
	resetCharter();
	startCharter();
	mocks.sent.length = 0;
});

afterEach(() => {
	resetCharter();
});

describe("copy", () => {
	it("explains the empty state cleanly", () => {
		expect(charterEmptyCopy()).toMatch(/autonomous run/i);
		expect(charterEmptyCopy()).toMatch(/No charter yet/);
	});

	it("notes that the agent cannot edit the charter", () => {
		expect(charterLedeCopy()).toMatch(/autonomous run/i);
		expect(charterLedeCopy()).toMatch(/cannot edit/i);
	});

	it("states that this runs in a container", () => {
		expect(containerCopy()).toBe("this runs in a container");
		expect(startConfirmCopy()).toMatch(/this runs in a container/i);
	});
});

describe("payload", () => {
	it("drops blank list rows before save", () => {
		const payload = charterPayload({
			...sampleFields,
			definition_of_done: ["tests pass", "  "],
			source_of_truth: [""],
		});
		expect(payload.definition_of_done).toEqual(["tests pass"]);
		expect(payload.source_of_truth).toEqual([]);
	});

	it("is structured fields, not a YAML string", () => {
		const payload = charterPayload(sampleFields);
		expect(payload.objective).toBe("Ship the importer.");
		expect(payload.boundary).toEqual(sampleFields.boundary);
	});
});

describe("preview", () => {
	it("is a frontmatter preview, not the only editor input", () => {
		const yaml = previewCharterYaml(sampleFields, "Notes.");
		expect(yaml).toMatch(/^---\n/);
		expect(yaml).toMatch(/objective:/);
		expect(yaml).toMatch(/Notes\./);
	});
});

describe("store", () => {
	it("asks the daemon for this workspace", () => {
		loadCharter("/ws");
		expect(mocks.sent).toEqual([{ type: "get_charter", workspace_path: "/ws" }]);
	});

	it("fills the draft from a present charter", () => {
		loadCharter("/ws");
		emit({
			type: "charter",
			seq: 1,
			workspace_path: "/ws",
			present: true,
			charter: sampleFields,
			notes: "Human context.",
		});
		expect(charter.present).toBe(true);
		expect(charter.draft.objective).toBe("Ship the importer.");
		expect(charter.notes).toBe("Human context.");
	});

	it("keeps the empty form when the file is absent", () => {
		loadCharter("/ws");
		emit({
			type: "charter",
			seq: 1,
			workspace_path: "/ws",
			present: false,
			charter: null,
			notes: "",
		});
		expect(charter.present).toBe(false);
		expect(charter.draft.objective).toBe("");
		expect(charterEmptyCopy()).toMatch(/No charter yet/);
	});

	it("ignores a document for a different workspace", () => {
		loadCharter("/ws");
		emit({
			type: "charter",
			seq: 1,
			workspace_path: "/other",
			present: true,
			charter: sampleFields,
		});
		expect(charter.present).toBe(false);
		expect(charter.draft.objective).toBe("");
	});

	it("saves structured fields through save_charter", () => {
		loadCharter("/ws");
		emit({
			type: "charter",
			seq: 1,
			workspace_path: "/ws",
			present: false,
			charter: null,
		});
		setObjective("Ship the importer.");
		setListItem("definition_of_done", 0, "tests pass");
		addListItem("source_of_truth");
		setListItem("source_of_truth", 0, "docs/spec.md");
		expect(saveCharter()).toBe(true);
		expect(mocks.sent.at(-1)).toEqual({
			type: "save_charter",
			workspace_path: "/ws",
			charter: charterPayload(charter.draft),
			notes: "",
		});
		const sent = mocks.sent.at(-1);
		expect(sent).toBeDefined();
		if (sent !== undefined && sent.type === "save_charter") {
			expect(typeof sent.charter).toBe("object");
			expect(sent.charter).not.toBeNull();
			expect(Array.isArray(sent.charter)).toBe(false);
		}
		emit({
			type: "charter",
			seq: 1,
			workspace_path: "/ws",
			present: true,
			charter: sampleFields,
		});
		expect(charter.present).toBe(true);
		expect(charter.saving).toBe(false);
	});

	it("keeps the draft when save is refused", () => {
		loadCharter("/ws");
		setObjective("x");
		saveCharter();
		emit({
			type: "error",
			seq: 1,
			code: "invalid_charter",
			message: "source_of_truth: path outside the workspace: /etc/passwd",
		});
		expect(charter.saving).toBe(false);
		expect(charter.draft.objective).toBe("x");
		expect(charter.error).toMatch(/source_of_truth/);
	});

	it("start is an explicit confirm that shows the wall", () => {
		loadCharter("/ws");
		emit({
			type: "charter",
			seq: 1,
			workspace_path: "/ws",
			present: true,
			charter: sampleFields,
		});
		beginStart();
		expect(charter.confirming).toBe(true);
		expect(startConfirmCopy()).toMatch(/boundaries and caps/i);
		cancelStart();
		expect(charter.confirming).toBe(false);
		beginStart();
		expect(confirmStart()).toBe(true);
		expect(mocks.sent.at(-1)).toEqual({
			type: "start_autonomy",
			workspace_path: "/ws",
			charter: charterPayload(charter.draft),
			notes: "",
		});
		emit({
			type: "autonomy_start",
			seq: 1,
			workspace_path: "/ws",
			ready: false,
			signed: true,
			error: "Install Podman",
		});
		expect(charter.starting).toBe(false);
		expect(charter.ready).toBe(false);
		expect(charter.error).toMatch(/Install Podman/);
	});
});

describe("shell memory cap (TD-5116)", () => {
	const capped = { ...sampleFields, caps: { ...sampleFields.caps, shell_memory_mb: 2048 } };

	function loadCapped(): void {
		loadCharter("/ws");
		emit({
			type: "charter",
			seq: 1,
			workspace_path: "/ws",
			present: true,
			charter: capped,
		});
	}

	it("a charter's cap survives Save and Start", () => {
		loadCapped();
		saveCharter();
		const saved = mocks.sent.at(-1);
		expect(saved?.type === "save_charter" && saved.charter.caps).toEqual({
			spend_usd: 12,
			wall_clock_hours: 4,
			max_iterations: 80,
			shell_memory_mb: 2048,
		});
		beginStart();
		confirmStart();
		const started = mocks.sent.at(-1);
		expect(started?.type).toBe("start_autonomy");
		expect(
			started?.type === "start_autonomy" &&
				(started.charter?.caps as Record<string, unknown>).shell_memory_mb,
		).toBe(2048);
	});

	it("an unset cap is left out, so the run keeps the workspace's", () => {
		const caps = charterPayload(sampleFields).caps as Record<string, unknown>;
		expect("shell_memory_mb" in caps).toBe(false);
		const nulled = { ...sampleFields, caps: { ...sampleFields.caps, shell_memory_mb: null } };
		expect("shell_memory_mb" in (charterPayload(nulled).caps as Record<string, unknown>)).toBe(
			false,
		);
	});

	it("the field sets it and clearing the field unsets it", () => {
		loadCharter("/ws");
		setShellMemory(4096);
		expect((charterPayload(charter.draft).caps as Record<string, unknown>).shell_memory_mb).toBe(
			4096,
		);
		setShellMemory(Number.NaN);
		expect(charter.draft.caps.shell_memory_mb).toBeNull();
		expect("shell_memory_mb" in (charterPayload(charter.draft).caps as Record<string, unknown>)).toBe(
			false,
		);
	});

	it("the preview and the sign card show it", () => {
		expect(previewCharterYaml(capped, "")).toMatch(/\n {2}shell_memory_mb: 2048\n/);
		expect(previewCharterYaml(sampleFields, "")).not.toMatch(/shell_memory_mb/);
		expect(shellMemoryCopy(capped.caps)).toBe("2048 MB per command");
		expect(shellMemoryCopy(sampleFields.caps)).toMatch(/caps\.shell_memory_mb, else half of RAM/);
	});
});
