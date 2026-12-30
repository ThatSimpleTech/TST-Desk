// Computer-use permission / integrity onboarding (TD-3302, TD-3303).
//
// The daemon sends `cu_permissions` on the first desktop CU attempt and
// in reply to `check_cu_permissions`. This store opens the same panel
// either way — Settings reopens the explanation; Retry re-probes.
// macOS copy is TCC. Windows copy is the missing grant dialog plus UIPI
// and the secure desktop. Linux copy is X11 no-gate honesty plus named
// Wayland / XTEST / display limits. The pane branches on `platform`.
// macOS also carries the host's own diagnosis (TD-4823): how the app is
// signed, whether a grant is stale (Settings shows ON for an older
// build), and a reset action — a window action, never a tool.
// Settings, Computer use also asks when it opens, for its own lines (TD-5591).
// An answer this window asked for opens no panel: a button that wants one
// opens it itself, and it may be closed again before the answer is there.

import { onConnectionState, onEvent, sendToDaemon } from "./connection-status.svelte.js";
import { isTauri } from "./open-file";
import { isBridged } from "./bridged-id";
import type { AgentBrowser, CuPermissions, DaemonEventUnion } from "./protocol";

const WINDOWS_REFUSE = new Set(["uipi", "secure_desktop"]);

export const cuPermissions = $state({
	open: false,
	granted: false,
	screenRecording: false,
	accessibility: false,
	screenRecordingUrl: "",
	accessibilityUrl: "",
	firstRun: false,
	probing: false,
	platform: "" as "" | "macos" | "windows" | "linux",
	noGate: "",
	uipi: "",
	secureDesktop: "",
	elevated: false,
	uipiApplies: false,
	secureDesktopApplies: false,
	sessionType: "",
	wayland: "",
	waylandApplies: false,
	xtest: "",
	xtestApplies: false,
	noDisplay: "",
	noDisplayApplies: false,
	actuationPath: "" as "" | "host" | "daemon" | "mock" | "none",
	signing: "" as "" | "identity" | "adhoc" | "unsigned",
	bundlePath: "",
	staleScreenRecording: false,
	staleAccessibility: false,
	unbundledDevBinary: false,
	fixScreenRecording: "",
	fixAccessibility: "",
	resetSupported: false,
	resetError: "",
	/** The agent's own browser; null until it is told, and with an older engine. */
	agentBrowser: null as AgentBrowser | null,
});

let started = false;
/** The answers this window asked for that have yet to come. */
let asked = 0;

/** Register the reducer. Unsubscribe for tests. */
export function startCuPermissions(): () => void {
	if (started) return () => {};
	started = true;
	const off = onEvent(reduce);
	const offState = onConnectionState((state) => {
		if (state === "connected") return;
		// The answers were lost with the connection (TD-5611).
		asked = 0;
		cuPermissions.probing = false;
	});
	return () => {
		started = false;
		off();
		offState();
	};
}

/** Reset for tests. */
export function resetCuPermissions(): void {
	cuPermissions.open = false;
	cuPermissions.granted = false;
	cuPermissions.screenRecording = false;
	cuPermissions.accessibility = false;
	cuPermissions.screenRecordingUrl = "";
	cuPermissions.accessibilityUrl = "";
	cuPermissions.firstRun = false;
	cuPermissions.probing = false;
	cuPermissions.platform = "";
	cuPermissions.noGate = "";
	cuPermissions.uipi = "";
	cuPermissions.secureDesktop = "";
	cuPermissions.elevated = false;
	cuPermissions.uipiApplies = false;
	cuPermissions.secureDesktopApplies = false;
	cuPermissions.sessionType = "";
	cuPermissions.wayland = "";
	cuPermissions.waylandApplies = false;
	cuPermissions.xtest = "";
	cuPermissions.xtestApplies = false;
	cuPermissions.noDisplay = "";
	cuPermissions.noDisplayApplies = false;
	cuPermissions.actuationPath = "";
	cuPermissions.signing = "";
	cuPermissions.bundlePath = "";
	cuPermissions.staleScreenRecording = false;
	cuPermissions.staleAccessibility = false;
	cuPermissions.unbundledDevBinary = false;
	cuPermissions.fixScreenRecording = "";
	cuPermissions.fixAccessibility = "";
	cuPermissions.resetSupported = false;
	cuPermissions.resetError = "";
	cuPermissions.agentBrowser = null;
	asked = 0;
	started = false;
}

function applyReport(event: CuPermissions): void {
	cuPermissions.granted = event.granted;
	cuPermissions.screenRecording = event.screen_recording;
	cuPermissions.accessibility = event.accessibility;
	cuPermissions.screenRecordingUrl = event.screen_recording_url;
	cuPermissions.accessibilityUrl = event.accessibility_url;
	cuPermissions.firstRun = event.first_run;
	cuPermissions.platform = event.platform;
	cuPermissions.noGate = event.no_gate;
	cuPermissions.uipi = event.uipi;
	cuPermissions.secureDesktop = event.secure_desktop;
	cuPermissions.elevated = event.elevated;
	cuPermissions.uipiApplies = event.uipi_applies;
	cuPermissions.secureDesktopApplies = event.secure_desktop_applies;
	cuPermissions.sessionType = event.session_type;
	cuPermissions.wayland = event.wayland;
	cuPermissions.waylandApplies = event.wayland_applies;
	cuPermissions.xtest = event.xtest;
	cuPermissions.xtestApplies = event.xtest_applies;
	cuPermissions.noDisplay = event.no_display;
	cuPermissions.noDisplayApplies = event.no_display_applies;
	// Optional on the wire: an older daemon omits the host diagnosis.
	cuPermissions.actuationPath = event.actuation_path ?? "";
	cuPermissions.signing = event.signing ?? "";
	cuPermissions.bundlePath = event.bundle_path ?? "";
	cuPermissions.staleScreenRecording = event.stale_screen_recording ?? false;
	cuPermissions.staleAccessibility = event.stale_accessibility ?? false;
	cuPermissions.unbundledDevBinary = event.unbundled_dev_binary ?? false;
	cuPermissions.fixScreenRecording = event.fix_screen_recording ?? "";
	cuPermissions.fixAccessibility = event.fix_accessibility ?? "";
	cuPermissions.resetSupported = event.reset_supported ?? false;
	cuPermissions.resetError = event.reset_error ?? "";
	cuPermissions.agentBrowser = event.agent_browser ?? null;
	cuPermissions.probing = false;
	// The first desktop call's report explains itself, whoever asked meanwhile.
	if (asked > 0 && !event.first_run) asked -= 1;
	else cuPermissions.open = true;
}

function reduce(event: DaemonEventUnion): void {
	if (event.type === "cu_permissions") {
		applyReport(event);
		return;
	}
	// Another computer's tool result is about that computer's grants; this
	// panel describes this one's (TD-5015).
	if (event.type === "tool_result" && isBridged(event.session_id)) return;
	// First deny still opens the panel if the connection event is late —
	// the tool result is the typed error the daemon already sent.
	if (event.type === "tool_result" && event.error_code === "permission_denied") {
		cuPermissions.open = true;
	}
	if (event.type === "tool_result" && event.error_code && WINDOWS_REFUSE.has(event.error_code)) {
		cuPermissions.open = true;
		cuPermissions.platform = "windows";
	}
}

/** Settings, Computer use opened: ask for what its lines say, and open nothing. */
export function askCuPermissions(): void {
	ask("check_cu_permissions");
}

/** Send one of the questions a report answers, and whether it went out. */
function ask(type: "check_cu_permissions" | "reset_cu_permissions"): boolean {
	const sent = sendToDaemon({ type });
	if (sent) asked += 1;
	return sent;
}

/** "Google Chrome 159": the agent's browser with its main version. */
export function agentBrowserName(browser: AgentBrowser): string {
	return `${browser.name ?? ""} ${(browser.version ?? "").split(".")[0]}`.trim();
}

/** Settings / wizard: ask the daemon and open the same copy. */
export function openCuPermissions(): void {
	cuPermissions.open = true;
	cuPermissions.probing = true;
	if (!ask("check_cu_permissions")) cuPermissions.probing = false;
}

/** Retry: re-probe without waiting on TCC or a grant dialog that does not exist. */
export function retryCuPermissions(): void {
	cuPermissions.probing = true;
	if (!ask("check_cu_permissions")) cuPermissions.probing = false;
}

/**
 * Reset this app's macOS TCC rows and re-request (TD-4823). The host runs
 * `tccutil reset` and prompts again; the fresh report closes `probing`.
 * User action from the pane only — never reachable from a tool.
 */
export function resetCuGrants(): void {
	cuPermissions.probing = true;
	cuPermissions.resetError = "";
	if (!ask("reset_cu_permissions")) cuPermissions.probing = false;
}

export function closeCuPermissions(): void {
	cuPermissions.open = false;
}

/** Open a System Settings deep link. Best-effort outside the Tauri shell. */
export async function openSystemSettings(url: string): Promise<boolean> {
	if (url === "") return false;
	if (!isTauri()) {
		if (typeof window === "undefined") return false;
		window.open(url);
		return true;
	}
	try {
		const { openUrl } = await import("@tauri-apps/plugin-opener");
		await openUrl(url);
		return true;
	} catch {
		return false;
	}
}
