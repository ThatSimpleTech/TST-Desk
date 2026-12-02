// @vitest-environment jsdom
//
// TD-5441: full trust for one paired device is given at the computer, after
// a disclosure naming every phone permission and the four acts no phone
// permission opens. These pin those words, what the list shows and sends,
// and how a phone's own pages open when it holds full trust.

import { afterEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount, type Component } from "svelte";
import type {
	ClientMessageUnion,
	DaemonEventUnion,
	RemoteDeviceSummary,
	SetupState,
} from "./protocol";

const mocks = vi.hoisted(() => ({
	sent: [] as ClientMessageUnion[],
	handlers: [] as ((e: DaemonEventUnion) => void)[],
}));

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handlers.push(handler);
		return () => {
			mocks.handlers = mocks.handlers.filter((h) => h !== handler);
		};
	},
	onConnectionState: () => () => {},
	sendToDaemon: (msg: ClientMessageUnion) => (mocks.sent.push(msg), true),
	// The phone's own "This device" block reads these.
	remoteAttach: { durable: false, storeNote: null },
	forgetRemoteTarget: () => {},
}));

import PairedDevices from "./components/PairedDevices.svelte";
import PhonePermissions from "./components/PhonePermissions.svelte";
import SettingsPane from "./components/SettingsPane.svelte";
import { openSettings, resetSettings, settings, startSettings } from "./settings.svelte.js";
import { PHONE_PERMISSIONS } from "./phone-permissions";
import {
	COMPUTER_ONLY_KEYS,
	FULL_TRUST_ACTS,
	FULL_TRUST_KEPT,
	NEVER_LIST_KEYS,
	canHoldFullTrust,
	fullTrustCopy,
	fullTrustWords,
} from "./device-trust";

let component: ReturnType<typeof mount> | null = null;

function show(what: Component<any>, props: Record<string, unknown> = {}): HTMLElement {
	const target = document.createElement("div");
	document.body.appendChild(target);
	component = mount(what, { target, props });
	flushSync();
	return target;
}

function press(root: ParentNode, label: string): void {
	const button = [...root.querySelectorAll("button")].find(
		(b) => (b.getAttribute("aria-label") ?? b.textContent?.trim()) === label,
	);
	if (!button) throw new Error(`no button "${label}"`);
	button.click();
	flushSync();
}

/** What the list sent about trust; it also asks for setup_state when it opens. */
function trustSent(): ClientMessageUnion[] {
	return mocks.sent.filter((m) => m.type === "set_device_trust");
}

function labels(root: ParentNode): string[] {
	return [...root.querySelectorAll("button")].map(
		(b) => b.getAttribute("aria-label") ?? b.textContent?.trim() ?? "",
	);
}

const PHONE: RemoteDeviceSummary = {
	id: "dev_0123456789ab",
	name: "Pixel 8",
	paired_at: "2026-11-20T18:00:00Z",
	last_seen: null,
	connected: false,
	kind: "phone",
};
const TOWER: RemoteDeviceSummary = { ...PHONE, id: "dev_aaaaaaaaaaaa", name: "tower", kind: "machine" };

afterEach(() => {
	if (component) unmount(component);
	component = null;
	document.body.innerHTML = "";
	mocks.sent = [];
	settings.remoteDevices = [];
	settings.deviceTrustNewer = false;
	settings.thisDeviceFullTrust = false;
});

describe("the words", () => {
	it("names every phone permission, the four never-list acts and the computer's own", () => {
		const keys = FULL_TRUST_ACTS.map((a) => a.key);
		expect(keys).toEqual([
			...PHONE_PERMISSIONS.map((p) => p.capability),
			...NEVER_LIST_KEYS,
			...COMPUTER_ONLY_KEYS,
		]);
		expect(NEVER_LIST_KEYS).toEqual(["release_stop", "shutdown", "key_elsewhere", "mail_server"]);
		const words = Object.fromEntries(FULL_TRUST_ACTS.map((a) => [a.key, a.words]));
		expect(words.release_stop).toBe("Release a computer-use Stop, even one pressed at this computer.");
		expect(words.shutdown).toBe(
			"Shut TST Desk down on this computer. Nothing on the device can start it again.",
		);
		expect(words.key_elsewhere).toBe("Send an API key already saved here to another server.");
		expect(words.mail_server).toBe(
			"Change the mail server without typing the mail password, so the saved password goes to the new server.",
		);
		// The owner's "full and complete access": the computer's own pages too.
		expect(words.configuration).toContain("Settings → Configuration");
		expect(words.audit_log).toBe("Read and export the audit log.");
		expect(words.folder_trust).toContain("Trust a project folder's own instructions");
		expect(words.drain).toContain("Hold every turn for a restart (drain)");
		expect(words.workspace_config).toBe(
			"Trust a project's own .tst/config.yaml, which can loosen the agent's limits and runs its worktree setup command.",
		);
	});

	it("says who decides and what stays", () => {
		const copy = fullTrustCopy("Pixel 8");
		expect(copy.title).toBe("Give Pixel 8 full trust?");
		expect(copy.lead).toContain("treated like this computer's own window");
		// Review round 1: refusing the four granting messages is no wall; say so.
		expect(FULL_TRUST_KEPT).toBe(
			"The four messages that give access (full trust, phone permissions, pairing another computer, a pairing code for a new device) are refused from every device. But a device with full trust can run anything on this computer, so it can do whatever the window can, giving access included.",
		);
		expect(copy.points).toContain(FULL_TRUST_KEPT);
		expect(JSON.stringify(copy)).not.toMatch(/No device can give|except for giving access/);
		expect(copy.points).toContain("Removing the device, or pairing it again, ends its full trust.");
		expect(copy.advice).toBe("Give full trust only to a device you would hand this computer to.");
	});

	it("never offers it for another computer", () => {
		expect(canHoldFullTrust(PHONE)).toBe(true);
		expect(canHoldFullTrust({ ...PHONE, kind: undefined })).toBe(true);
		expect(canHoldFullTrust(TOWER)).toBe(false);
	});

	it("says since when", () => {
		expect(fullTrustWords(PHONE)).toBe("");
		expect(fullTrustWords({ ...PHONE, full_trust: true, full_trust_since: "bad" })).toBe("Full trust");
		expect(fullTrustWords({ ...PHONE, full_trust: true, full_trust_since: "2026-12-02T09:00:00Z" })).toMatch(
			/^Full trust since /,
		);
	});
});

describe("Phones and devices", () => {
	it("gives full trust only after the disclosure", () => {
		settings.remoteDevices = [PHONE, TOWER];
		const root = show(PairedDevices, { canManage: true });
		expect(labels(root)).not.toContain("Give tower full trust");
		press(root, "Give Pixel 8 full trust");
		const dialog = root.querySelector('[role="dialog"]');
		expect(dialog?.getAttribute("aria-label")).toBe("Give Pixel 8 full trust?");
		const listed = [...(dialog?.querySelectorAll('[aria-label="What full trust allows"] li') ?? [])];
		expect(listed.map((li) => li.textContent?.trim())).toEqual(FULL_TRUST_ACTS.map((a) => a.words));
		expect(trustSent()).toEqual([]);
		press(root, "Keep as is");
		expect(trustSent()).toEqual([]);
		press(root, "Give Pixel 8 full trust");
		press(root, "Give full trust");
		expect(trustSent()).toEqual([
			{ type: "set_device_trust", device_id: PHONE.id, full_trust: true },
		]);
		expect(root.querySelector('[role="dialog"]')).toBeNull();
	});

	it("shows who holds it and takes it away in one press", () => {
		settings.remoteDevices = [{ ...PHONE, full_trust: true, full_trust_since: "2026-12-02T09:00:00Z" }];
		const root = show(PairedDevices, { canManage: true });
		expect(root.querySelector(".trust")?.textContent).toMatch(/^Full trust since /);
		press(root, "Remove full trust from Pixel 8");
		expect(root.querySelector('[role="dialog"]')).toBeNull();
		expect(trustSent()).toEqual([
			{ type: "set_device_trust", device_id: PHONE.id, full_trust: false },
		]);
	});

	it("offers nothing to change from a phone, and nothing over a newer file", () => {
		settings.remoteDevices = [PHONE];
		let root = show(PairedDevices, { canManage: false });
		expect(labels(root)).toEqual([]);
		unmount(component!);
		settings.deviceTrustNewer = true;
		root = show(PairedDevices, { canManage: true });
		expect(labels(root)).not.toContain("Give Pixel 8 full trust");
		expect(root.textContent).toContain("Full trust was saved by a newer TST Desk");
	});

	it("tells the permissions block that full trust is not narrowed by it", () => {
		settings.remoteDevices = [PHONE];
		let root = show(PhonePermissions);
		expect(root.textContent).not.toContain("A device with full trust can do all of these");
		unmount(component!);
		settings.remoteDevices = [{ ...PHONE, full_trust: true }];
		root = show(PhonePermissions);
		expect(root.textContent).toContain("A device with full trust can do all of these");
	});
});

function emit(extra: Partial<SetupState>): void {
	const event: SetupState = {
		type: "setup_state",
		seq: 1,
		has_api_key: true,
		key_required: true,
		presets: [],
		active_preset: "",
		...extra,
	};
	for (const handler of [...mocks.handlers]) handler(event);
	flushSync();
}

describe("this device's own trust", () => {
	it("follows its own replies and keeps it through a frame sent to every phone", () => {
		const stop = startSettings();
		try {
			emit({ this_device_full_trust: true });
			expect(settings.thisDeviceFullTrust).toBe(true);
			emit({});
			expect(settings.thisDeviceFullTrust).toBe(true);
			emit({ this_device_full_trust: false });
			expect(settings.thisDeviceFullTrust).toBe(false);
			emit({ this_device_full_trust: true, device_trust_newer: true });
			expect(settings.deviceTrustNewer).toBe(true);
			resetSettings();
			expect(settings.thisDeviceFullTrust).toBe(false);
			expect(settings.deviceTrustNewer).toBe(false);
		} finally {
			stop();
		}
	});
});

describe("a phone's own Settings", () => {
	const MCP_OFF = "Adding or changing MCP servers from a phone is turned off.";

	it("says it holds full trust and opens the MCP page and trusted folders", () => {
		const stop = startSettings();
		try {
			openSettings("devices");
			const root = show(SettingsPane);
			emit({ this_device_full_trust: false });
			expect(root.textContent).not.toContain("The computer gave this device full trust");
			emit({ this_device_full_trust: true });
			expect(root.textContent).toContain("The computer gave this device full trust");
			expect(root.textContent).toContain("can run anything on it");
			openSettings("mcp");
			flushSync();
			expect(root.textContent).not.toContain(MCP_OFF);
			emit({ this_device_full_trust: false });
			expect(root.textContent).toContain(MCP_OFF);
			// The trusted folders list, which only the computer's window showed.
			openSettings("policy");
			flushSync();
			expect(root.querySelector('[aria-label="Trusted project folders"]')).toBeNull();
			emit({ this_device_full_trust: true });
			expect(root.querySelector('[aria-label="Trusted project folders"]')).not.toBeNull();
		} finally {
			stop();
			resetSettings();
		}
	});
});
