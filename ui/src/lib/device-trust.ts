// Full trust for one paired device (TD-5441): the words, and the small
// decisions around them. No store and no DOM, so the disclosure is testable
// on its own: it is what a person reads before giving a device everything a
// phone can ask for, and a softer sentence here would be a weaker warning.

import type { RemoteDeviceSummary } from "./protocol";

export interface FullTrustAct {
	/** The phone permission's capability, or the never-list act's name. */
	key: string;
	words: string;
}

/** Every phone permission, the four acts no phone permission opens (TD-5301),
 *  then what only the computer's own window could do before. */
export const FULL_TRUST_ACTS: FullTrustAct[] = [
	{
		key: "mcp_servers",
		words:
			"Add, change and remove MCP servers: programs this computer runs as you, outside the approval system.",
	},
	{ key: "approval_switches", words: "Turn approval prompts off for every session." },
	{ key: "models_and_keys", words: "Add models and API keys, and choose the server a key is sent to." },
	{
		key: "computer_use",
		words: "Turn computer use on, give it control of the screen, and hide its glow and cursor.",
	},
	{
		key: "unattended_runs",
		words: "Start autonomous runs, run a scheduled job now, and create or change scheduled jobs.",
	},
	{ key: "release_stop", words: "Release a computer-use Stop, even one pressed at this computer." },
	{
		key: "shutdown",
		words: "Shut TST Desk down on this computer. Nothing on the device can start it again.",
	},
	{ key: "key_elsewhere", words: "Send an API key already saved here to another server." },
	{
		key: "mail_server",
		words:
			"Change the mail server without typing the mail password, so the saved password goes to the new server.",
	},
	{
		key: "configuration",
		words:
			"Change any setting in Settings → Configuration, or put config.yaml's last working copy back.",
	},
	{ key: "audit_log", words: "Read and export the audit log." },
	{
		key: "folder_trust",
		words:
			"Trust a project folder's own instructions after being shown them in full, or stop trusting one.",
	},
	{ key: "steering_edits", words: "Accept or edit the agent's proposed changes to instruction files." },
	{
		key: "drain",
		words:
			"Hold every turn for a restart (drain), remove a model, look for model servers on this computer, and decide what happens to a newer version's data.",
	},
	{ key: "run_permissions", words: "Set a turn's own allow and deny rules, as tst run does." },
	{
		key: "workspace_config",
		words:
			"Trust a project's own .tst/config.yaml, which can loosen the agent's limits and runs its worktree setup command.",
	},
	{
		key: "remove_devices",
		words: "Remove paired devices and computers, reconnect a computer, and cancel a pairing code.",
	},
];

/** The four acts no phone permission opens, which full trust does. */
export const NEVER_LIST_KEYS = ["release_stop", "shutdown", "key_elsewhere", "mail_server"];

/** What only the computer's own window could do, which full trust does too. */
export const COMPUTER_ONLY_KEYS = [
	"configuration",
	"audit_log",
	"folder_trust",
	"steering_edits",
	"drain",
	"run_permissions",
	"workspace_config",
	"remove_devices",
];

/** What refusing the four granting messages does, and does not, mean. */
export const FULL_TRUST_KEPT =
	"The four messages that give access (full trust, phone permissions, pairing another computer, a pairing code for a new device) are refused from every device. But a device with full trust can run anything on this computer, so it can do whatever the window can, giving access included.";

export interface FullTrustCopy {
	title: string;
	lead: string;
	/** What stays true afterwards. Each is something a person would not guess. */
	points: string[];
	advice: string;
}

export function fullTrustCopy(name: string): FullTrustCopy {
	return {
		title: `Give ${name} full trust?`,
		lead:
			`${name} is then treated like this computer's own window, ` +
			"with no phone permission switched on here and no prompt on this computer. " +
			`Anyone holding ${name} can:`,
		points: [
			FULL_TRUST_KEPT,
			"What the device changes stays after you take full trust away or remove the device.",
			"Removing the device, or pairing it again, ends its full trust.",
		],
		advice: "Give full trust only to a device you would hand this computer to.",
	};
}

/** Another computer is a machine peer, never given full trust. */
export function canHoldFullTrust(device: RemoteDeviceSummary): boolean {
	return device.kind !== "machine";
}

/** "Full trust since 2 Dec", or "" for a device without it. */
export function fullTrustWords(device: RemoteDeviceSummary): string {
	if (device.full_trust !== true) return "";
	const since = device.full_trust_since ? new Date(device.full_trust_since) : null;
	if (since === null || Number.isNaN(since.getTime())) return "Full trust";
	const day = since.toLocaleDateString([], { day: "numeric", month: "short" });
	return `Full trust since ${day}`;
}
