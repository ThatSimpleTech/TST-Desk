// @vitest-environment jsdom
//
// Tests for the settings store (TD-1703).
//
// jsdom because the appearance section stamps `data-theme` on <html> and
// reads localStorage. The store guards a missing store; the tests stub
// one so persistence is actually exercised (TD-1411).
//
// The store touches the daemon only through connection-status's
// sendToDaemon/onEvent, so the tests mock exactly that seam and drive the
// same setup_state / policy_rules events the daemon emits.
//
// Two things here are worth more than the rest: a tier that leaves its model
// to discovery must never render as an empty editable field, and the key
// section must not hold a credential anywhere in store state.

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import type { ClientMessageUnion, DaemonEventUnion, SetupState } from "./protocol";

const mocks = vi.hoisted(() => ({
	handler: null as ((e: DaemonEventUnion) => void) | null,
	sent: [] as ClientMessageUnion[],
	sendOk: true,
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
		return mocks.sendOk;
	},
}));

import {
	settings,
	startSettings,
	resetSettings,
	openSettings,
	closeSettings,
	setSection,
	setTheme,
	isDiscovered,
	saveSlug,
	refreshModelCards,
	saveContextWindow,
	loadRules,
	revokeRule,
	setSkipAllApprovals,
	setLoadGlobalMemory,
	setAwakeOnBattery,
	setCoworker,
	setVoice,
	setRemoteAttach,
	setEngine,
	setCuIndicators,
	setCuPolicy,
	setJudgments,
	storeNamedKey,
	createNamedSource,
	deleteNamedKey,
	renameCredential,
	saveCredentialHost,
	saveTierCredential,
	selectedCredential,
	credentialHost,
	saveMcpServer,
	setMcpServerEnabled,
	deleteMcpServer,
	saveMcpSecret,
	deleteMcpSecret,
} from "./settings.svelte.js";

function emit(event: DaemonEventUnion): void {
	mocks.handler?.(event);
}

// Node 26's experimental localStorage is off unless --localstorage-file
// is set; jsdom does not always install one either. Appearance is the
// only section that reads it, so the store already guards — the test
// has to supply a store if it wants to assert persistence (TD-1411).
const memory = new Map<string, string>();
const storageStub: Storage = {
	get length() {
		return memory.size;
	},
	clear: () => memory.clear(),
	getItem: (k: string) => memory.get(k) ?? null,
	key: (i: number) => [...memory.keys()][i] ?? null,
	removeItem: (k: string) => void memory.delete(k),
	setItem: (k: string, v: string) => void memory.set(k, v),
};

function setupState(over: Partial<SetupState> = {}): SetupState {
	return {
		type: "setup_state",
		seq: 1,
		has_api_key: true,
		key_required: true,
		presets: ["budget", "local", "tst-default"],
		active_preset: "local",
		tier_slugs: { brain: null, worker: null, validator: null },
		...over,
	};
}

beforeEach(() => {
	mocks.handler = null;
	mocks.sent = [];
	mocks.sendOk = true;
	memory.clear();
	vi.stubGlobal("localStorage", storageStub);
	resetSettings();
	document.documentElement.removeAttribute("data-theme");
});

afterEach(() => {
	vi.unstubAllGlobals();
});

describe("engine", () => {
	it("defaults to native and records a grok setup_state", () => {
		startSettings();
		expect(settings.engine).toBe("native");
		emit(
			setupState({
				engine: "grok",
				grok_available: true,
				grok_binary: "/Users/me/.grok/bin/grok",
				key_required: false,
			}),
		);
		expect(settings.engine).toBe("grok");
		expect(settings.grokAvailable).toBe(true);
		expect(settings.grokBinary).toBe("/Users/me/.grok/bin/grok");
		expect(settings.keyRequired).toBe(false);
	});

	it("sends set_engine", () => {
		startSettings();
		setEngine("grok");
		expect(mocks.sent).toEqual([{ type: "set_engine", kind: "grok" }]);
	});
});

describe("opening", () => {
	it("opens on a section and closes", () => {
		startSettings();
		openSettings("model");
		expect(settings.open).toBe(true);
		expect(settings.section).toBe("model");
		setSection("policy");
		expect(settings.section).toBe("policy");
		closeSettings();
		expect(settings.open).toBe(false);
	});
});

describe("appearance", () => {
	it("stamps an explicit choice on the document", () => {
		startSettings();
		setTheme("dark");
		expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
		setTheme("light");
		expect(document.documentElement.getAttribute("data-theme")).toBe("light");
	});

	it("clears the attribute for system rather than resolving it", () => {
		// Resolving to light/dark here would freeze the choice at whatever the
		// OS was on startup; the media query re-answers it when the OS flips.
		startSettings();
		setTheme("dark");
		setTheme("system");
		expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
	});

	it("survives a restart", () => {
		const stop = startSettings();
		setTheme("dark");
		stop();
		resetSettings();
		startSettings();
		expect(settings.theme).toBe("dark");
		expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
	});

	it("falls back to system on a junk stored value", () => {
		localStorage.setItem("tst-desk:theme", "chartreuse");
		startSettings();
		expect(settings.theme).toBe("system");
	});

	it("falls back to system when there is no localStorage at all", () => {
		vi.stubGlobal("localStorage", undefined);
		startSettings();
		expect(settings.theme).toBe("system");
		setTheme("dark");
		expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
	});
});

describe("model section", () => {
	it("reads presets and slugs from setup_state", () => {
		startSettings();
		emit(setupState({ tier_slugs: { brain: "qwen3.8:27b", worker: null, validator: null } }));
		expect(settings.activePreset).toBe("local");
		expect(settings.presets).toContain("budget");
		expect(settings.tierSlugs.brain).toBe("qwen3.8:27b");
	});

	it("marks an unset tier as discovered, not as blank", () => {
		startSettings();
		emit(setupState());
		expect(isDiscovered("brain")).toBe(true);
		expect(settings.tierSlugs.brain).toBeNull();
	});

	it("invents nothing when the daemon omits the field", () => {
		startSettings();
		const { tier_slugs: _omitted, ...withoutSlugs } = setupState();
		emit(withoutSlugs as SetupState);
		expect(settings.tierSlugs).toEqual({});
	});

	it("sends set_tier_slug for the active preset", () => {
		startSettings();
		emit(setupState());
		saveSlug("brain", "qwen3.8:27b");
		expect(mocks.sent).toEqual([
			{ type: "set_tier_slug", preset: "local", tier: "brain", slug: "qwen3.8:27b" },
		]);
		expect(settings.savingTier).toBe("brain");
	});

	it("trims, and refuses a blank slug", () => {
		startSettings();
		emit(setupState());
		saveSlug("brain", "   ");
		expect(mocks.sent).toEqual([]);
		saveSlug("brain", "  qwen3.8:27b  ");
		expect(mocks.sent[0]).toMatchObject({ slug: "qwen3.8:27b" });
	});

	it("ends the in-flight save on the acking setup_state", () => {
		startSettings();
		emit(setupState());
		saveSlug("brain", "qwen3.8:27b");
		expect(settings.savingTier).toBe("brain");
		emit(setupState({ tier_slugs: { brain: "qwen3.8:27b", worker: null, validator: null } }));
		expect(settings.savingTier).toBeNull();
	});

	it("does not leave a save hanging when the socket is down", () => {
		startSettings();
		emit(setupState());
		mocks.sendOk = false;
		saveSlug("brain", "qwen3.8:27b");
		expect(settings.savingTier).toBeNull();
	});
});

describe("model cards (TD-5185)", () => {
	const card = {
		input_price: 2,
		output_price: 10,
		cache_read_price: 0.2,
		context_window: 1048576,
		max_output_tokens: 65536,
		card: "ok" as const,
		detail: null,
	};

	it("sends refresh_model_cards for the active preset, once while in flight", () => {
		startSettings();
		emit(setupState());
		refreshModelCards();
		refreshModelCards();
		expect(mocks.sent).toEqual([{ type: "refresh_model_cards", preset: "local" }]);
		expect(settings.refreshingCards).toBe(true);
	});

	it("takes the stored numbers from the acking setup_state", () => {
		startSettings();
		emit(setupState());
		refreshModelCards();
		emit(setupState({ tier_cards: { brain: card } }));
		expect(settings.refreshingCards).toBe(false);
		expect(settings.tierCards.brain).toEqual(card);
	});

	it("sends a hand-set context window, and only a changed whole number", () => {
		startSettings();
		emit(setupState({ tier_cards: { brain: card } }));
		saveContextWindow("brain", card.context_window);
		saveContextWindow("brain", Number.NaN);
		expect(mocks.sent).toEqual([]);
		saveContextWindow("brain", 131072);
		expect(mocks.sent).toEqual([
			{ type: "set_tier_context_window", preset: "local", tier: "brain", context_window: 131072 },
		]);
		expect(settings.savingWindowTier).toBe("brain");
		emit({ type: "error", seq: 0, code: "bad_request", message: "no" } as DaemonEventUnion);
		expect(settings.savingWindowTier).toBeNull();
	});

	it("ends the refresh on an error reply", () => {
		startSettings();
		emit(setupState());
		refreshModelCards();
		emit({ type: "error", seq: 0, code: "bad_request", message: "no" } as DaemonEventUnion);
		expect(settings.refreshingCards).toBe(false);
	});

	it("does not leave a refresh hanging when the socket is down", () => {
		startSettings();
		emit(setupState());
		mocks.sendOk = false;
		refreshModelCards();
		expect(settings.refreshingCards).toBe(false);
	});

	it("invents no numbers when the daemon omits the field", () => {
		startSettings();
		emit(setupState());
		expect(settings.tierCards).toEqual({});
	});
});

describe("policy section", () => {
	it("asks for the attached session's rules", () => {
		startSettings();
		loadRules("s-1");
		expect(mocks.sent).toEqual([{ type: "list_policy_rules", session_id: "s-1" }]);
	});

	it("asks for nothing with no session, and holds no stale rules", () => {
		startSettings();
		loadRules("s-1");
		emit({ type: "policy_rules", seq: 2, rules: [{ tool: "fs_read", args: "**", effect: "auto" }] });
		expect(settings.rules).toHaveLength(1);

		mocks.sent = [];
		loadRules(null);
		expect(mocks.sent).toEqual([]);
		expect(settings.rules).toEqual([]);
	});

	it("revokes by tool and args, and takes the refreshed list from the daemon", () => {
		startSettings();
		loadRules("s-1");
		emit({ type: "policy_rules", seq: 2, rules: [{ tool: "fs_read", args: "**", effect: "auto" }] });
		mocks.sent = [];

		revokeRule("fs_read", "**");
		expect(mocks.sent).toEqual([
			{ type: "revoke_policy_rule", session_id: "s-1", tool: "fs_read", args: "**" },
		]);
		// Not spliced locally — the daemon's reply is what empties it.
		expect(settings.rules).toHaveLength(1);
		emit({ type: "policy_rules", seq: 3, rules: [] });
		expect(settings.rules).toEqual([]);
	});

	it("cannot revoke without a session", () => {
		startSettings();
		loadRules(null);
		revokeRule("fs_read", "**");
		expect(mocks.sent).toEqual([]);
	});

	it("shows no local rules under another computer's session, even a late reply (TD-5015)", () => {
		startSettings();
		loadRules("s-1");
		emit({ type: "policy_rules", seq: 2, rules: [{ tool: "fs_read", args: "**", effect: "auto" }] });
		mocks.sent = [];

		loadRules("r1:mch_0123456789ab");
		expect(settings.rules).toEqual([]);
		emit({ type: "policy_rules", seq: 3, rules: [{ tool: "fs_read", args: "**", effect: "auto" }] });
		expect(settings.rules).toEqual([]);
		revokeRule("fs_read", "**");
		expect(mocks.sent).toEqual([]);
	});

	it("reads skip-all from setup_state", () => {
		startSettings();
		emit(setupState({ skip_all_approvals: true }));
		expect(settings.skipAllApprovals).toBe(true);
	});

	it("treats an omitted skip-all field as off", () => {
		startSettings();
		emit(setupState({ skip_all_approvals: true }));
		const { skip_all_approvals: _omitted, ...without } = setupState();
		emit(without as SetupState);
		expect(settings.skipAllApprovals).toBe(false);
	});

	it("sends set_skip_all_approvals and waits for the ack", () => {
		startSettings();
		emit(setupState());
		setSkipAllApprovals(true);
		expect(mocks.sent).toEqual([{ type: "set_skip_all_approvals", enabled: true }]);
		// Not flipped locally — setup_state is the source of truth.
		expect(settings.skipAllApprovals).toBe(false);
		emit(setupState({ skip_all_approvals: true }));
		expect(settings.skipAllApprovals).toBe(true);
	});

	it("reads load-global-memory from setup_state and defaults off", () => {
		startSettings();
		expect(settings.loadGlobalMemory).toBe(false);
		emit(setupState({ load_global_memory: true }));
		expect(settings.loadGlobalMemory).toBe(true);
	});

	it("sends set_load_global_memory and waits for the ack", () => {
		startSettings();
		emit(setupState());
		setLoadGlobalMemory(true);
		expect(mocks.sent).toEqual([{ type: "set_load_global_memory", enabled: true }]);
		expect(settings.loadGlobalMemory).toBe(false);
		emit(setupState({ load_global_memory: true }));
		expect(settings.loadGlobalMemory).toBe(true);
	});
});

describe("the computer awake on battery too (TD-5598)", () => {
	it("is not offered before the engine says, nor by one that does not know it", () => {
		startSettings();
		expect(settings.awakeOnBattery).toBeNull();
		emit(setupState());
		expect(settings.awakeOnBattery).toBeNull();
	});

	it("sends the switch and shows what the engine answers", () => {
		startSettings();
		emit(setupState({ awake_on_battery: false }));
		setAwakeOnBattery(true);
		expect(mocks.sent).toEqual([{ type: "set_awake_on_battery", enabled: true }]);
		expect(settings.awakeOnBattery).toBe(false);
		emit(setupState({ awake_on_battery: true }));
		expect(settings.awakeOnBattery).toBe(true);
	});
});

describe("coworker", () => {
	it("defaults on before the daemon speaks", () => {
		startSettings();
		expect(settings.coworkerEnabled).toBe(true);
	});

	it("reads coworker from setup_state", () => {
		startSettings();
		emit(setupState({ coworker_enabled: false }));
		expect(settings.coworkerEnabled).toBe(false);
	});

	it("treats an omitted coworker field as on", () => {
		startSettings();
		emit(setupState({ coworker_enabled: false }));
		const { coworker_enabled: _omitted, ...without } = setupState();
		emit(without as SetupState);
		expect(settings.coworkerEnabled).toBe(true);
	});

	it("sends set_coworker and waits for the ack", () => {
		startSettings();
		emit(setupState());
		setCoworker(false);
		expect(mocks.sent).toEqual([{ type: "set_coworker", enabled: false }]);
		expect(settings.coworkerEnabled).toBe(true);
		emit(setupState({ coworker_enabled: false }));
		expect(settings.coworkerEnabled).toBe(false);
	});
});

describe("voice", () => {
	it("defaults off before the daemon speaks", () => {
		startSettings();
		expect(settings.voiceEnabled).toBe(false);
		expect(settings.voiceHasEndpoint).toBe(false);
	});

	it("reads voice from setup_state", () => {
		startSettings();
		emit(setupState({ voice_enabled: true, voice_has_endpoint: true }));
		expect(settings.voiceEnabled).toBe(true);
		expect(settings.voiceHasEndpoint).toBe(true);
	});

	it("sends set_voice and waits for the ack", () => {
		startSettings();
		emit(setupState());
		setVoice(true);
		expect(mocks.sent).toEqual([{ type: "set_voice", enabled: true }]);
		expect(settings.voiceEnabled).toBe(false);
		emit(setupState({ voice_enabled: true }));
		expect(settings.voiceEnabled).toBe(true);
	});
});

describe("remote attach", () => {
	it("defaults off before the daemon speaks", () => {
		startSettings();
		expect(settings.remoteAttachEnabled).toBe(false);
		expect(settings.remoteBind).toBeNull();
	});

	it("reads the toggle and bound address from setup_state", () => {
		startSettings();
		emit(setupState({ remote_attach_enabled: true, remote_bind: "100.64.1.5" }));
		expect(settings.remoteAttachEnabled).toBe(true);
		expect(settings.remoteBind).toBe("100.64.1.5");
	});

	it("treats omitted remote-attach fields as off", () => {
		startSettings();
		emit(setupState({ remote_attach_enabled: true, remote_bind: "100.64.1.5" }));
		const { remote_attach_enabled: _on, remote_bind: _addr, ...without } = setupState();
		emit(without as SetupState);
		expect(settings.remoteAttachEnabled).toBe(false);
		expect(settings.remoteBind).toBeNull();
	});

	it("sends set_remote_attach and waits for the ack", () => {
		startSettings();
		emit(setupState());
		setRemoteAttach(true);
		expect(mocks.sent).toEqual([{ type: "set_remote_attach", enabled: true }]);
		expect(settings.remoteAttachEnabled).toBe(false);
		emit(setupState({ remote_attach_enabled: true, remote_bind: "100.64.1.5" }));
		expect(settings.remoteAttachEnabled).toBe(true);
		expect(settings.remoteBind).toBe("100.64.1.5");
	});

	it("never holds a remote token in store state", () => {
		startSettings();
		emit(setupState({ remote_attach_enabled: true, remote_bind: "100.64.1.5" }));
		const dumped = JSON.stringify(settings);
		expect(dumped).not.toMatch(/remote-token|remote_token|"token":/);
	});
});

describe("computer-use indicators", () => {
	it("defaults glow, cursor, and real display on", () => {
		startSettings();
		expect(settings.cuGlow).toBe(true);
		expect(settings.cuAgentCursor).toBe(true);
		expect(settings.cuShowOnRealDisplay).toBe(true);
	});

	it("reads the three bits from setup_state", () => {
		startSettings();
		emit(
			setupState({
				cu_glow: false,
				cu_agent_cursor: false,
				cu_show_on_real_display: true,
			}),
		);
		expect(settings.cuGlow).toBe(false);
		expect(settings.cuAgentCursor).toBe(false);
		expect(settings.cuShowOnRealDisplay).toBe(true);
	});

	it("treats omitted glow/cursor/real-display as on", () => {
		startSettings();
		emit(
			setupState({
				cu_glow: false,
				cu_agent_cursor: false,
				cu_show_on_real_display: false,
			}),
		);
		const {
			cu_glow: _g,
			cu_agent_cursor: _c,
			cu_show_on_real_display: _r,
			...without
		} = setupState();
		emit(without as SetupState);
		expect(settings.cuGlow).toBe(true);
		expect(settings.cuAgentCursor).toBe(true);
		expect(settings.cuShowOnRealDisplay).toBe(true);
	});

	it("sends set_cu_indicators and waits for the ack", () => {
		startSettings();
		emit(setupState());
		setCuIndicators({ glow: false });
		expect(mocks.sent).toEqual([
			{
				type: "set_cu_indicators",
				glow: false,
				agent_cursor: true,
				show_on_real_display: true,
			},
		]);
		expect(settings.cuGlow).toBe(true);
		emit(setupState({ cu_glow: false }));
		expect(settings.cuGlow).toBe(false);
	});

	it("sends set_cu_policy from the computer-use section", () => {
		startSettings();
		emit(setupState({ cu_enabled: true, cu_mode: "background", cu_denied_apps: [] }));
		setCuPolicy({ mode: "full_control", deniedApps: ["Bank"] });
		expect(mocks.sent).toEqual([
			{
				type: "set_cu_policy",
				enabled: true,
				mode: "full_control",
				unhide_on_finish: true,
				denied_apps: ["Bank"],
			},
		]);
		emit(setupState({ cu_mode: "full_control", cu_denied_apps: ["Bank"] }));
		expect(settings.cuMode).toBe("full_control");
		expect(settings.cuDeniedApps).toEqual(["Bank"]);
	});

	it("reads a damaged computer-use policy as Off with its reason (CU-20)", () => {
		startSettings();
		emit(setupState({ cu_enabled: false, cu_policy_damaged: "the file is not valid YAML" }));
		expect(settings.cuEnabled).toBe(false);
		expect(settings.cuPolicyDamaged).toBe("the file is not valid YAML");
		emit(setupState({ cu_enabled: false }));
		expect(settings.cuPolicyDamaged).toBeNull();
	});

	it("sends set_judgments and reads the ack (TD-708 dev)", () => {
		startSettings();
		emit(setupState({ judgments_verification: false, judgments_confidence_threshold: 0.6 }));
		expect(settings.judgmentsVerification).toBe(false);
		setJudgments({ verification: true, confidenceThreshold: 0.7 });
		expect(mocks.sent).toEqual([
			{
				type: "set_judgments",
				verification: true,
				semantic_breaker: false,
				candidate_selection: false,
				confidence_threshold: 0.7,
				max_state_chars: 2000,
				backend: "worker",
				typesafe_credential: null,
			},
		]);
		emit(
			setupState({
				judgments_verification: true,
				judgments_semantic_breaker: true,
				judgments_confidence_threshold: 0.7,
			}),
		);
		expect(settings.judgmentsVerification).toBe(true);
		expect(settings.judgmentsSemanticBreaker).toBe(true);
		expect(settings.judgmentsConfidenceThreshold).toBe(0.7);
		// A daemon too old to send the fields reads as all-off, never invented.
		emit(setupState({ judgments_verification: undefined }));
	});

	it("switches the judgment backend and reads key presence", () => {
		startSettings();
		emit(
			setupState({
				judgments_backend: "worker",
				judgments_typesafe_credential: "typesafe",
				judgments_typesafe_key_stored: true,
			}),
		);
		expect(settings.judgmentsBackend).toBe("worker");
		expect(settings.judgmentsTypesafeKeyStored).toBe(true);
		setJudgments({ backend: "typesafe" });
		expect(mocks.sent).toEqual([
			{
				type: "set_judgments",
				verification: false,
				semantic_breaker: false,
				candidate_selection: false,
				confidence_threshold: 0.6,
				max_state_chars: 2000,
				backend: "typesafe",
				typesafe_credential: null,
			},
		]);
		emit(setupState({ judgments_backend: "typesafe" }));
		expect(settings.judgmentsBackend).toBe("typesafe");
	});

	it("sends the chosen TypeSafe credential", () => {
		startSettings();
		emit(setupState({ judgments_typesafe_credential: "typesafe" }));
		setJudgments({ typesafeCredential: "openrouter-2" });
		expect(mocks.sent).toEqual([
			{
				type: "set_judgments",
				verification: false,
				semantic_breaker: false,
				candidate_selection: false,
				confidence_threshold: 0.6,
				max_state_chars: 2000,
				backend: "worker",
				typesafe_credential: "openrouter-2",
			},
		]);
	});

	it("resets judgment toggles to all-off defaults", () => {
		startSettings();
		emit(setupState({ judgments_verification: true, judgments_semantic_breaker: true }));
		resetSettings();
		expect(settings.judgmentsVerification).toBe(false);
		expect(settings.judgmentsSemanticBreaker).toBe(false);
		expect(settings.judgmentsCandidateSelection).toBe(false);
	});
});

describe("key section", () => {
	it("reads key presence and requirement from setup_state", () => {
		startSettings();
		emit(setupState({ has_api_key: false, key_required: false }));
		expect(settings.hasApiKey).toBe(false);
		expect(settings.keyRequired).toBe(false);
	});

	it("holds no credential anywhere in store state", () => {
		// §2.2. The store carries presence, never the value — which is why
		// the daemon acks with setup_state instead of echoing the key.
		startSettings();
		emit(setupState({ has_api_key: true }));
		expect(JSON.stringify(settings)).not.toMatch(/sk-|api_key/);
	});

	it("lists named keys from setup_state and never the secret (TD-1717)", () => {
		startSettings();
		emit(
			setupState({
				credentials: [
					{ id: "openrouter", name: "OpenRouter", stored: true },
					{ id: "local", name: "Local", stored: false },
				],
				tier_credentials: { brain: "openrouter", worker: null, validator: null },
				tier_loopback: { brain: false, worker: true, validator: true },
			}),
		);
		expect(settings.credentials.map((c) => c.name)).toEqual(["OpenRouter", "Local"]);
		expect(selectedCredential("brain")).toBe("openrouter");
		expect(selectedCredential("worker")).toBe("");
		expect(JSON.stringify(settings)).not.toMatch(/sk-/);
	});

	it("exposes a named key's host from setup_state (TD-1718)", () => {
		startSettings();
		emit(
			setupState({
				credentials: [
					{
						id: "openrouter",
						name: "OpenRouter",
						stored: true,
						base_url: "https://example.test/v1",
					},
					{ id: "local", name: "Local", stored: false },
				],
				tier_credentials: { brain: "openrouter", worker: "local", validator: null },
			}),
		);
		expect(credentialHost("openrouter")).toBe("https://example.test/v1");
		expect(credentialHost("local")).toBeNull();
	});

	it("storeNamedKey sends name and key, not a guessed id", () => {
		startSettings();
		storeNamedKey("Local", "  sk-lab-1  ");
		expect(mocks.sent).toEqual([
			{ type: "set_api_key", api_key: "sk-lab-1", name: "Local", credential: null },
		]);
	});

	it("storeNamedKey includes a host only when one is typed (TD-1722)", () => {
		startSettings();
		storeNamedKey("TOWER", "sk-lab-1", undefined, " http://tower.example.ts.net:4000/v1 ");
		expect(mocks.sent).toEqual([
			{
				type: "set_api_key",
				api_key: "sk-lab-1",
				name: "TOWER",
				credential: null,
				base_url: "http://tower.example.ts.net:4000/v1",
			},
		]);
	});

	it("createNamedSource adds a catalog row without a secret (TD-1723)", () => {
		startSettings();
		createNamedSource("TOWER", " http://tower.example.ts.net:4000/v1 ");
		createNamedSource("Local");
		expect(mocks.sent).toEqual([
			{
				type: "set_credential",
				name: "TOWER",
				base_url: "http://tower.example.ts.net:4000/v1",
			},
			{ type: "set_credential", name: "Local" },
		]);
		expect(JSON.stringify(mocks.sent)).not.toMatch(/sk-/);
	});

	it("storeNamedKey can target an existing catalog id (TD-1723)", () => {
		startSettings();
		storeNamedKey("OPENROUTER", "  sk-lab-1  ", "openrouter-2");
		expect(mocks.sent).toEqual([
			{
				type: "set_api_key",
				api_key: "sk-lab-1",
				name: "OPENROUTER",
				credential: "openrouter-2",
			},
		]);
	});

	it("saveCredentialHost writes empty to clear the host (TD-1722)", () => {
		startSettings();
		saveCredentialHost("tower", "TOWER", "http://tower.example.ts.net:4000/v1");
		saveCredentialHost("tower", "TOWER", "  ");
		expect(mocks.sent).toEqual([
			{
				type: "set_credential",
				credential: "tower",
				name: "TOWER",
				base_url: "http://tower.example.ts.net:4000/v1",
			},
			{ type: "set_credential", credential: "tower", name: "TOWER", base_url: "" },
		]);
	});

	it("saveTierCredential writes the given name's id", () => {
		startSettings();
		emit(setupState({ active_preset: "local" }));
		saveTierCredential("brain", "local");
		expect(mocks.sent).toEqual([
			{ type: "set_tier_credential", preset: "local", tier: "brain", credential: "local" },
		]);
	});

	it("deleteNamedKey and rename stay on the catalog, never a secret", () => {
		startSettings();
		renameCredential("local", "Home lab");
		deleteNamedKey("local");
		expect(mocks.sent).toEqual([
			{ type: "set_credential", credential: "local", name: "Home lab" },
			{ type: "delete_credential", credential: "local" },
		]);
	});
});

describe("mcp section", () => {
	it("lists servers from setup_state and does not invent them", () => {
		startSettings();
		expect(settings.mcpServers).toEqual([]);
		emit(
			setupState({
				mcp_servers: [
					{
						id: "example",
						transport: "stdio",
						command: ["python", "-m", "some_mcp"],
						url: "",
						enabled: true,
					},
				],
			}),
		);
		expect(settings.mcpServers).toEqual([
			{
				id: "example",
				transport: "stdio",
				command: ["python", "-m", "some_mcp"],
				url: "",
				enabled: true,
				// TD-5279: no phone touched it.
				originDevice: "",
				originAt: "",
				excludedTools: [],
				values: [],
			},
		]);
	});

	it("keeps env and header names, never a value (TD-5110)", () => {
		startSettings();
		emit(
			setupState({
				mcp_servers: [
					{
						id: "gh",
						transport: "stdio",
						command: ["true"],
						url: "",
						enabled: true,
						env: [
							{ name: "GITHUB_TOKEN", source: "keychain", entry: "github_token", stored: true },
							{ name: "LOG_LEVEL", source: "literal", entry: "", stored: false },
						],
					},
					{
						id: "loop",
						transport: "http",
						command: [],
						url: "http://127.0.0.1:9/mcp",
						enabled: true,
						headers: [
							{ name: "Authorization", source: "keychain", entry: "authorization", stored: false },
						],
					},
				],
			}),
		);
		expect(settings.mcpServers.map((s) => s.values)).toEqual([
			[
				{ name: "GITHUB_TOKEN", source: "keychain", stored: true },
				{ name: "LOG_LEVEL", source: "literal", stored: false },
			],
			[{ name: "Authorization", source: "keychain", stored: false }],
		]);
		saveMcpSecret("gh", " GITHUB_TOKEN ", " tok-123456789 ");
		saveMcpSecret("loop", "Authorization", "Bearer tok-123456789");
		saveMcpSecret("ghost", "X", "tok-123456789");
		saveMcpSecret("gh", "X", "   ");
		deleteMcpSecret("loop", "Authorization");
		expect(mocks.sent).toEqual([
			{ type: "set_mcp_secret", server_id: "gh", target: "env", name: "GITHUB_TOKEN", value: "tok-123456789" },
			{
				type: "set_mcp_secret",
				server_id: "loop",
				target: "header",
				name: "Authorization",
				value: "Bearer tok-123456789",
			},
			{ type: "delete_mcp_secret", server_id: "loop", target: "header", name: "Authorization" },
		]);
		expect(JSON.stringify(settings)).not.toContain("tok-123456789");
	});

	it("carries tools the daemon left out, with reasons (TD-5104)", () => {
		startSettings();
		emit(
			setupState({
				mcp_servers: [
					{
						id: "example",
						transport: "stdio",
						command: ["true"],
						url: "",
						enabled: true,
						excluded_tools: [{ name: "files.read", reason: "name may only use letters, digits, _ and -" }],
					},
				],
			}),
		);
		expect(settings.mcpServers[0].excludedTools).toEqual([
			{ name: "files.read", reason: "name may only use letters, digits, _ and -" },
		]);
	});

	it("add / disable / remove send the verbs", () => {
		startSettings();
		emit(
			setupState({
				mcp_servers: [
					{
						id: "example",
						transport: "stdio",
						command: ["true"],
						url: "",
						enabled: true,
					},
				],
			}),
		);
		saveMcpServer({
			id: "loop",
			transport: "http",
			command: [],
			url: "http://127.0.0.1:9/mcp",
			enabled: true,
		});
		setMcpServerEnabled("example", false);
		deleteMcpServer("example");
		expect(mocks.sent).toEqual([
			{
				type: "set_mcp_server",
				id: "loop",
				transport: "http",
				command: [],
				url: "http://127.0.0.1:9/mcp",
				enabled: true,
			},
			{
				type: "set_mcp_server",
				id: "example",
				transport: "stdio",
				command: ["true"],
				url: "",
				enabled: false,
			},
			{ type: "delete_mcp_server", id: "example" },
		]);
	});

	it("disable does not invent a server the daemon never sent", () => {
		startSettings();
		emit(setupState({ mcp_servers: [] }));
		setMcpServerEnabled("ghost", false);
		expect(mocks.sent).toEqual([]);
	});
});

describe("speech flags (TD-4701)", () => {
	it("reads speech_enabled and speech_ready from setup_state", () => {
		startSettings();
		emit(setupState({ speech_enabled: true, speech_ready: true }));
		expect(settings.speechEnabled).toBe(true);
		expect(settings.speechReady).toBe(true);
	});

	it("stays off when the daemon omits the fields", () => {
		startSettings();
		emit(setupState());
		expect(settings.speechEnabled).toBe(false);
		expect(settings.speechReady).toBe(false);
	});
});
