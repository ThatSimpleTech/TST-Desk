// What an organisation's policy file manages, as Settings shows it (TD-5419).
//
// The daemon enforces the policy and refuses every write to a pinned key;
// these helpers only let a control say so before anyone tries. They read
// setup_state's `managed` and nothing else, so the window never decides on
// its own what the policy pins.

import type { NoticeSpec } from "./error-copy";
import type { ManagedState } from "./protocol";

/**
 * Whether the policy manages config key *key* (dotted, a section or a leaf).
 * A lock on a section covers every key under it, and a lock on a key inside
 * a section means the section as a whole cannot be saved here either. The
 * daemon sends what a broken file holds closed as locked keys too, so this
 * never decides that itself (AGENTS §6).
 */
export function isManaged(managed: ManagedState | null | undefined, key: string): boolean {
	if (!managed || managed.state === "ignored") return false;
	return (managed.locked_keys ?? []).some(
		(locked) => locked === key || key.startsWith(`${locked}.`) || locked.startsWith(`${key}.`),
	);
}

/** What a managed control says under it; "" when there is no policy in force. */
export function managedNote(managed: ManagedState | null | undefined): string {
	if (!managed) return "";
	if (managed.state === "broken") {
		const at = managed.line ? `, line ${managed.line}` : "";
		return `Held at its most restrictive: your organisation's policy file (${managed.path}${at}) could not be read.`;
	}
	return managed.state === "active" ? `Managed by your organisation (${managed.path}).` : "";
}

/** Whether the policy decides the automatic-updates switch: the daemon
 *  sends the value the updater follows (null when the file leaves it to the
 *  person). A release line alone does not decide the switch (review round 9). */
export function updatesManaged(managed: ManagedState | null | undefined): boolean {
	if (!managed || managed.state === "ignored") return false;
	return managed.automatic_updates != null;
}

/**
 * Why the allow-list keeps this MCP server from starting, or "" when it may
 * run. The daemon says which servers it refuses; the window only words it.
 */
export function mcpRefusal(managed: ManagedState | null | undefined, serverId: string): string {
	if (!managed || !(managed.blocked_mcp_servers ?? []).includes(serverId)) return "";
	return `MCP server ${serverId} is not one your organisation allows (policy file ${managed.path}).`;
}

/** The banner for a policy file that could not be read. Null otherwise:
 *  an ignored file is Doctor's to explain, and an active one changes nothing to warn of. */
export function managedBrokenNotice(managed: ManagedState | null | undefined): NoticeSpec | null {
	if (!managed || managed.state !== "broken") return null;
	const at = managed.line ? ` at line ${managed.line}` : "";
	const why = managed.reason ? `: ${managed.reason}` : "";
	const body = [
		`${managed.path} could not be read${at}${why}.`,
		"TST Desk runs at its most restrictive until it is fixed.",
		...(managed.closed ?? []),
		"Your chats stay readable.",
	];
	return {
		severity: "banner",
		title: "Your organisation's policy file could not be read",
		body: body.join(" "),
	};
}
