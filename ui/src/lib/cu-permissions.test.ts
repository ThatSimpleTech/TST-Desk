// @vitest-environment jsdom
//
// Computer-use permission panel (TD-3302, TD-3303): mock denied opens
// the same copy Settings reopens; Windows first-run is integrity copy;
// Retry re-probes.

import { describe, it, expect, beforeEach, vi } from "vitest";
import type { ClientMessageUnion, CuPermissions, DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
	handler: null as ((e: DaemonEventUnion) => void) | null,
	sent: [] as ClientMessageUnion[],
	sendOk: true,
	stateHandler: null as ((state: string) => void) | null,
}));

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handler = handler;
		return () => {
			mocks.handler = null;
		};
	},
	onConnectionState: (handler: (state: string) => void) => {
		mocks.stateHandler = handler;
		return () => {
			mocks.stateHandler = null;
		};
	},
	sendToDaemon: (msg: ClientMessageUnion) => {
		mocks.sent.push(msg);
		return mocks.sendOk;
	},
}));

import {
	cuPermissions,
	startCuPermissions,
	resetCuPermissions,
	askCuPermissions,
	openCuPermissions,
	retryCuPermissions,
	resetCuGrants,
	closeCuPermissions,
} from "./cu-permissions.svelte.js";

function emit(event: DaemonEventUnion): void {
	mocks.handler?.(event);
}

function report(over: Partial<CuPermissions> = {}): CuPermissions {
	return {
		type: "cu_permissions",
		seq: 1,
		granted: false,
		screen_recording: false,
		accessibility: false,
		screen_recording_url:
			"x-apple.systemsettings:com.apple.preferences.privacy-security.ScreenCapture",
		accessibility_url:
			"x-apple.systemsettings:com.apple.preferences.privacy-security.accessibility",
		first_run: true,
		platform: "macos",
		no_gate: "",
		uipi: "",
		secure_desktop: "",
		elevated: false,
		uipi_applies: false,
		secure_desktop_applies: false,
		session_type: "",
		wayland: "",
		wayland_applies: false,
		xtest: "",
		xtest_applies: false,
		no_display: "",
		no_display_applies: false,
		...over,
	};
}

beforeEach(() => {
	mocks.handler = null;
	mocks.sent = [];
	mocks.sendOk = true;
	resetCuPermissions();
});

describe("cu_permissions event", () => {
	it("opens the panel with both TCC names' status", () => {
		startCuPermissions();
		emit(report());
		expect(cuPermissions.open).toBe(true);
		expect(cuPermissions.granted).toBe(false);
		expect(cuPermissions.screenRecording).toBe(false);
		expect(cuPermissions.accessibility).toBe(false);
		expect(cuPermissions.screenRecordingUrl).toContain("ScreenCapture");
		expect(cuPermissions.accessibilityUrl).toContain("accessibility");
		expect(cuPermissions.firstRun).toBe(true);
	});

	it("opens on a typed permission_denied tool result", () => {
		startCuPermissions();
		emit({
			type: "tool_result",
			seq: 2,
			session_id: "sess-1",
			tool_call_id: "c1",
			status: "error",
			output: "denied",
			truncated: false,
			error_code: "permission_denied",
		});
		expect(cuPermissions.open).toBe(true);
	});

	it("opens Windows copy on a first-run windows event", () => {
		startCuPermissions();
		emit(
			report({
				platform: "windows",
				granted: true,
				screen_recording: true,
				accessibility: true,
				screen_recording_url: "",
				accessibility_url: "",
				no_gate: "Windows has no equivalent of macOS TCC",
				uipi: "higher integrity level; elevated windows discard input",
				secure_desktop: "no workaround",
				uipi_applies: true,
				secure_desktop_applies: true,
			}),
		);
		expect(cuPermissions.open).toBe(true);
		expect(cuPermissions.platform).toBe("windows");
		expect(cuPermissions.granted).toBe(true);
		expect(cuPermissions.noGate).toContain("TCC");
		expect(cuPermissions.uipi).toContain("integrity");
		expect(cuPermissions.secureDesktop).toContain("no workaround");
		expect(cuPermissions.uipiApplies).toBe(true);
	});

	it("opens on a typed uipi tool result", () => {
		startCuPermissions();
		emit({
			type: "tool_result",
			seq: 2,
			session_id: "sess-1",
			tool_call_id: "c1",
			status: "error",
			output: "UIPI discarded input",
			truncated: false,
			error_code: "uipi",
		});
		expect(cuPermissions.open).toBe(true);
		expect(cuPermissions.platform).toBe("windows");
	});

	it("opens Linux copy on a first-run linux event", () => {
		startCuPermissions();
		emit(
			report({
				platform: "linux",
				granted: true,
				screen_recording: true,
				accessibility: true,
				screen_recording_url: "",
				accessibility_url: "",
				no_gate: "X11 has no equivalent of macOS TCC",
				session_type: "x11",
			}),
		);
		expect(cuPermissions.open).toBe(true);
		expect(cuPermissions.platform).toBe("linux");
		expect(cuPermissions.granted).toBe(true);
		expect(cuPermissions.noGate).toContain("TCC");
		expect(cuPermissions.sessionType).toBe("x11");
		expect(cuPermissions.waylandApplies).toBe(false);
	});

	it("keeps Wayland limits on a linux event", () => {
		startCuPermissions();
		emit(
			report({
				platform: "linux",
				granted: false,
				screen_recording_url: "",
				accessibility_url: "",
				no_gate: "X11 has no equivalent of macOS TCC",
				session_type: "wayland",
				wayland: "This is a Wayland session",
				wayland_applies: true,
			}),
		);
		expect(cuPermissions.platform).toBe("linux");
		expect(cuPermissions.granted).toBe(false);
		expect(cuPermissions.sessionType).toBe("wayland");
		expect(cuPermissions.waylandApplies).toBe(true);
		expect(cuPermissions.wayland).toContain("Wayland");
	});

	it("opens on a typed secure_desktop tool result", () => {
		startCuPermissions();
		emit({
			type: "tool_result",
			seq: 2,
			session_id: "sess-1",
			tool_call_id: "c1",
			status: "error",
			output: "secure desktop",
			truncated: false,
			error_code: "secure_desktop",
		});
		expect(cuPermissions.open).toBe(true);
		expect(cuPermissions.platform).toBe("windows");
	});

	it("ignores another computer's tool results (TD-5015)", () => {
		startCuPermissions();
		for (const error_code of ["permission_denied", "uipi", "secure_desktop"]) {
			emit({
				type: "tool_result",
				seq: 2,
				session_id: "sess-1:mch_0123456789ab",
				tool_call_id: "c1",
				status: "error",
				output: "denied there",
				truncated: false,
				error_code,
			});
		}
		expect(cuPermissions.open).toBe(false);
	});
});

describe("settings reopen and retry", () => {
	it("settings reopen sends check_cu_permissions", () => {
		startCuPermissions();
		openCuPermissions();
		expect(cuPermissions.open).toBe(true);
		expect(mocks.sent).toEqual([{ type: "check_cu_permissions" }]);
		expect(cuPermissions.probing).toBe(true);
		emit(report({ first_run: false, granted: false }));
		expect(cuPermissions.probing).toBe(false);
		expect(cuPermissions.firstRun).toBe(false);
	});

	it("retry re-probes and can flip granted", () => {
		startCuPermissions();
		emit(report());
		retryCuPermissions();
		expect(mocks.sent).toEqual([{ type: "check_cu_permissions" }]);
		emit(
			report({
				granted: true,
				screen_recording: true,
				accessibility: true,
				first_run: false,
			}),
		);
		expect(cuPermissions.granted).toBe(true);
		expect(cuPermissions.probing).toBe(false);
		expect(cuPermissions.open).toBe(true);
	});

	it("close hides the panel", () => {
		startCuPermissions();
		emit(report());
		closeCuPermissions();
		expect(cuPermissions.open).toBe(false);
	});
});

describe("host diagnosis and reset (TD-4823)", () => {
	it("carries the host diagnosis", () => {
		startCuPermissions();
		emit(
			report({
				actuation_path: "host",
				signing: "adhoc",
				bundle_path: "/Applications/TST Desk.app",
				stale_screen_recording: true,
				stale_accessibility: false,
				unbundled_dev_binary: false,
				fix_screen_recording: "Reset grants",
				fix_accessibility: "",
				reset_supported: true,
				reset_error: "",
			}),
		);
		expect(cuPermissions.actuationPath).toBe("host");
		expect(cuPermissions.signing).toBe("adhoc");
		expect(cuPermissions.bundlePath).toContain("TST Desk.app");
		expect(cuPermissions.staleScreenRecording).toBe(true);
		expect(cuPermissions.staleAccessibility).toBe(false);
		expect(cuPermissions.fixScreenRecording).toBe("Reset grants");
		expect(cuPermissions.resetSupported).toBe(true);
	});

	it("defaults the host diagnosis when an older daemon omits it", () => {
		startCuPermissions();
		emit(report());
		expect(cuPermissions.actuationPath).toBe("");
		expect(cuPermissions.signing).toBe("");
		expect(cuPermissions.staleScreenRecording).toBe(false);
		expect(cuPermissions.staleAccessibility).toBe(false);
		expect(cuPermissions.unbundledDevBinary).toBe(false);
		expect(cuPermissions.resetSupported).toBe(false);
		expect(cuPermissions.resetError).toBe("");
	});

	it("reset grants sends reset_cu_permissions and clears the last error", () => {
		startCuPermissions();
		emit(report({ reset_supported: true, reset_error: "tccutil exited 1" }));
		expect(cuPermissions.resetError).toBe("tccutil exited 1");
		resetCuGrants();
		expect(mocks.sent).toEqual([{ type: "reset_cu_permissions" }]);
		expect(cuPermissions.probing).toBe(true);
		expect(cuPermissions.resetError).toBe("");
		emit(report({ reset_supported: true, stale_screen_recording: false }));
		expect(cuPermissions.probing).toBe(false);
	});

	it("reset grants does not hang probing when the socket is down", () => {
		startCuPermissions();
		mocks.sendOk = false;
		resetCuGrants();
		expect(mocks.sent).toEqual([{ type: "reset_cu_permissions" }]);
		expect(cuPermissions.probing).toBe(false);
	});
});

describe("Settings, Computer use asks for its lines (TD-5591)", () => {
	const chrome = { name: "Google Chrome", version: "159.0.8154.112", why: "" };
	const answer = (over: Partial<CuPermissions> = {}): CuPermissions =>
		report({ first_run: false, accessibility: true, agent_browser: chrome, ...over });

	it("takes the answer and opens no panel", () => {
		startCuPermissions();
		askCuPermissions();
		expect(mocks.sent).toEqual([{ type: "check_cu_permissions" }]);
		emit(answer());
		expect(cuPermissions.open).toBe(false);
		expect(cuPermissions.accessibility).toBe(true);
		expect(cuPermissions.agentBrowser).toEqual(chrome);
		// Only that one answer: the next report is shown as ever.
		emit(answer());
		expect(cuPermissions.open).toBe(true);
	});

	it("keeps a panel open that somebody opened meanwhile, and the first desktop call's too", () => {
		startCuPermissions();
		askCuPermissions();
		openCuPermissions();
		emit(answer());
		expect(cuPermissions.open).toBe(true);
		closeCuPermissions();
		askCuPermissions();
		emit(answer({ first_run: true }));
		expect(cuPermissions.open).toBe(true);
	});

	it("stays closed when the answers come after somebody closed it", () => {
		startCuPermissions();
		askCuPermissions(); // the page opens, and "Show explanation" follows at once
		openCuPermissions();
		emit(answer());
		closeCuPermissions();
		emit(answer());
		expect(cuPermissions.open).toBe(false);
		retryCuPermissions();
		closeCuPermissions();
		emit(answer());
		expect(cuPermissions.open).toBe(false);
	});

	it("waits for no answer when the question didn't go out", () => {
		startCuPermissions();
		mocks.sendOk = false;
		askCuPermissions();
		emit(answer());
		expect(cuPermissions.open).toBe(true);
	});

	it("waits for no answer that was lost with the connection (TD-5611)", () => {
		startCuPermissions();
		askCuPermissions();
		openCuPermissions();
		mocks.stateHandler?.("reconnecting");
		expect(cuPermissions.probing).toBe(false);
		closeCuPermissions();
		mocks.stateHandler?.("connected");
		emit(answer());
		expect(cuPermissions.open).toBe(true);
	});

	it("knows no browser with an older engine", () => {
		startCuPermissions();
		askCuPermissions();
		emit(report({ first_run: false }));
		expect(cuPermissions.agentBrowser).toBeNull();
	});
});
