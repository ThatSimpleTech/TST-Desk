// What an organisation's policy file manages, as Settings shows it (TD-5419).
//
// The daemon enforces the policy and refuses every write to a pinned key;
// these helpers only let a control say so before anyone tries. They read
// setup_state's `managed` and nothing else, so the window never decides on
// its own what the policy pins.

import type { NoticeSpec } from "./error-copy";
import type { ManagedState } from "./protocol";

/** The sections a policy file that cannot be read holds at their most
 *  restrictive (the daemon's STRICT_SECTIONS: `policy` is skip-all). */
const STRICT_SECTIONS: ReadonlySet<string> = new Set(["shell", "sandbox", "remote", "policy"]);

/**
 * Whether the policy manages config key *key* (dotted, a section or a leaf).
 * A lock on a section covers every key under it, and a lock on a key inside
 * a section means the section as a whole cannot be saved here either.
 */
export function isManaged(managed: ManagedState | null | undefined, key: string): boolean {
	if (!managed) return false;
	if (managed.state === "broken") return STRICT_SECTIONS.has(key.split(".", 1)[0]);
	if (managed.state !== "active") return false;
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

/** Whether the policy decides automatic updates (a broken file turns them off). */
export function updatesManaged(managed: ManagedState | null | undefined): boolean {
	if (!managed) return false;
	if (managed.state === "broken") return true;
	return managed.state === "active" && managed.automatic_updates != null;
}

/**
 * Why the allow-list keeps this MCP server from starting, in the daemon's
 * words, or "" when it may run. Matched by id, command or URL, as the daemon
 * matches it; a file that cannot be read allows none.
 */
export function mcpRefusal(
	managed: ManagedState | null | undefined,
	server: { id: string; command: string[]; url: string },
): string {
	if (!managed || managed.state === "ignored") return "";
	const allowed = managed.state === "broken" ? [] : managed.allow?.mcp_servers;
	if (allowed == null) return "";
	const names = [server.id, server.url, server.command[0] ?? "", server.command.join(" ")];
	if (names.some((name) => name !== "" && allowed.includes(name))) return "";
	return `MCP server ${server.id} is not one your organisation allows (policy file ${managed.path}).`;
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
