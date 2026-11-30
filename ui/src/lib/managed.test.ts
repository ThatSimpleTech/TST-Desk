// TD-5419: what the organisation's policy file manages, as Settings reads
// it from setup_state, and the banner for a file that cannot be read.

import { afterEach, describe, expect, it } from "vitest";
import type { DaemonEventUnion, ManagedState } from "./protocol";
import {
	isManaged,
	managedBrokenNotice,
	managedNote,
	mcpRefusal,
	updatesManaged,
} from "./managed";
import { banners, clearNotifications, notifyEvent, toasts } from "./notifications.svelte.js";
import { daemonErrorCopy } from "./error-copy";

const PATH = "/etc/tst-desk/policy.yaml";

function policy(over: Partial<ManagedState> = {}): ManagedState {
	return { path: PATH, state: "active", locked_keys: [], ...over };
}

afterEach(() => clearNotifications());

describe("isManaged", () => {
	const active = policy({ locked_keys: ["judgments.verification", "sandbox", "policy.skip_all"] });

	it.each([
		["the locked key itself", "judgments.verification", true],
		["the section a locked key sits in", "judgments", true],
		["a key under a locked section", "sandbox.default", true],
		["skip all", "policy.skip_all", true],
		["a sibling of a locked key", "judgments.semantic_breaker", false],
		["a key that only shares a prefix of letters", "sandboxes", false],
		["an unrelated key", "engine.kind", false],
	])("an active policy manages %s: %s → %s", (_what, key, expected) => {
		expect(isManaged(active, key)).toBe(expected);
	});

	it("manages nothing with no policy, or an ignored one", () => {
		expect(isManaged(null, "sandbox")).toBe(false);
		expect(isManaged(undefined, "sandbox")).toBe(false);
		expect(isManaged(policy({ state: "ignored", locked_keys: ["sandbox"] }), "sandbox")).toBe(false);
	});

	it("holds what the daemon says a broken file closes, and nothing else", () => {
		// The daemon sends the strict sections as locked keys (AGENTS §6).
		const broken = policy({
			state: "broken",
			line: 7,
			locked_keys: ["remote", "sandbox", "shell", "policy.skip_all"],
		});
		for (const key of ["shell", "sandbox.default", "remote.bind", "policy.skip_all"]) {
			expect(isManaged(broken, key)).toBe(true);
		}
		for (const key of ["judgments", "engine.kind", "notify.email", "presets.local"]) {
			expect(isManaged(broken, key)).toBe(false);
		}
		expect(isManaged(policy({ state: "broken", locked_keys: [] }), "shell")).toBe(false);
	});
});

describe("managedNote", () => {
	it("names the file for an active policy", () => {
		expect(managedNote(policy())).toBe(`Managed by your organisation (${PATH}).`);
	});

	it("names the file and line for a broken one", () => {
		expect(managedNote(policy({ state: "broken", line: 12 }))).toBe(
			`Held at its most restrictive: your organisation's policy file (${PATH}, line 12) could not be read.`,
		);
	});

	it("says nothing with no policy in force", () => {
		expect(managedNote(null)).toBe("");
		expect(managedNote(policy({ state: "ignored" }))).toBe("");
	});
});

describe("updates and MCP servers", () => {
	it("manages automatic updates when the daemon says the updater follows the policy", () => {
		expect(updatesManaged(policy({ automatic_updates: false }))).toBe(true);
		// A release line alone leaves the switch to the person (round 9).
		expect(updatesManaged(policy({ channel_pin: "0.5" }))).toBe(false);
		expect(updatesManaged(policy({ automatic_updates: null }))).toBe(false);
		// Broken only by a lock: the updater still follows update.yaml.
		expect(updatesManaged(policy({ state: "broken", automatic_updates: null }))).toBe(false);
		expect(updatesManaged(policy({ state: "broken", automatic_updates: false }))).toBe(true);
		expect(updatesManaged(policy({ state: "ignored", automatic_updates: false }))).toBe(false);
	});

	it("marks only the MCP servers the daemon says it refuses", () => {
		const blocked = policy({ blocked_mcp_servers: ["other"] });
		expect(mcpRefusal(blocked, "docs")).toBe("");
		expect(mcpRefusal(blocked, "other")).toBe(
			`MCP server other is not one your organisation allows (policy file ${PATH}).`,
		);
		expect(mcpRefusal(policy(), "other")).toBe("");
		expect(mcpRefusal(null, "other")).toBe("");
	});
});

describe("the broken-policy banner", () => {
	const closed = [
		`Remote attach is off because your organisation's policy file (${PATH}, line 3) could not be read.`,
	];

	function setup(managed: ManagedState | null): void {
		notifyEvent({ type: "setup_state", seq: 1, managed } as unknown as DaemonEventUnion);
	}

	it("names the file, the line and what it closed, and says the chats stay readable", () => {
		setup(policy({ state: "broken", line: 3, reason: "mapping values are not allowed here", closed }));
		const banner = banners.find((b) => b.key === "policy:broken");
		expect(banner?.title).toBe("Your organisation's policy file could not be read");
		expect(banner?.body).toContain(`${PATH} could not be read at line 3: mapping values are not allowed here.`);
		expect(banner?.body).toContain(closed[0]);
		expect(banner?.body).toContain("Your chats stay readable.");
	});

	it("raises nothing for an ignored or active file, and goes once the file reads", () => {
		setup(policy({ state: "ignored", reason: "this user can change it" }));
		setup(policy());
		expect(banners).toHaveLength(0);
		setup(policy({ state: "broken", line: 3, closed }));
		expect(banners).toHaveLength(1);
		setup(policy());
		expect(banners).toHaveLength(0);
		expect(managedBrokenNotice(null)).toBeNull();
	});

	it("shows a refused Settings change in the daemon's words", () => {
		const message = `Managed by your organisation (${PATH}).`;
		expect(daemonErrorCopy("managed_by_policy", message)).toEqual({
			severity: "toast",
			title: "Not saved",
			body: message,
		});
		notifyEvent({ type: "error", code: "managed_by_policy", message } as unknown as DaemonEventUnion);
		expect(toasts.at(-1)?.body).toBe(message);
	});
});
