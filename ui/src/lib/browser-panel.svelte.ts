// TST Desk's own browser, the window's side (TD-5471).
//
// The host owns the browser: one tab per chat, keyed by the chat's session
// id. This store only mirrors what the host reports, from `browser_tabs()` at
// start and the `browser-tab` event after that, and sends the person's
// address bar and buttons back as commands. It never guesses a tab into
// being: a tab exists here once the host says it does.

import { invoke } from "@tauri-apps/api/core";
import { isTauri } from "./open-file";
import { reachable } from "./space-server";
import type { PlaceRect } from "./browser-place";

export interface BrowserTab {
	tab: string;
	url: string;
	title: string;
	loading: boolean;
	/** The label of the window the page is shown in, or null when parked. */
	window: string | null;
	/** The person stopped the browser for this chat: the host refuses the
	 *  model's requests for the tab until Resume. */
	stopped: boolean;
	/** Files this tab saved to the Downloads folder. */
	downloads: string[];
}

export interface BrowserTabEvent extends BrowserTab {
	/** The tab is gone. */
	closed: boolean;
	/** Set only on the event for the tab's creation. */
	opened_by: "model" | "person" | null;
}

export type BrowserAction = "back" | "forward" | "reload";

export const browserPanel = $state({
	tabs: {} as Record<string, BrowserTab>,
	/** Whether the host answered `browser_tabs()`; null until it is asked. */
	available: null as boolean | null,
	/** This window's label; null outside the app or until it is known. */
	windowLabel: null as string | null,
	/** The last address-bar or button failure, for the tab it happened in. */
	notice: null as { tab: string; text: string } | null,
});

const SEARCH_URL = "https://duckduckgo.com/?q=";
/** Addresses the browser opens as typed: web pages, local files and the rest it can load. */
const TYPED_SCHEME = /^(?:https?:\/\/|file:\/\/|about:|data:|blob:)/i;
/** A path on this computer, opened as a local file. */
const LOCAL_PATH = /^\/[^\s]/;
const LOOPBACK = /^(?:localhost|127(?:\.\d{1,3}){3})(?::\d{1,5})?(?:[/?#]|$)/i;
const LABEL = "[\\p{L}\\p{N}](?:[\\p{L}\\p{N}-]*[\\p{L}\\p{N}])?";
// The last label must start with a letter, so "3.14" is a search, not a host.
const HOST = new RegExp(`^(?:${LABEL}\\.)+\\p{L}[\\p{L}\\p{N}-]*(?::\\d{1,5})?(?:[/?#]|$)`, "iu");
const IPV4 = /^\d{1,3}(?:\.\d{1,3}){3}(?::\d{1,5})?(?:[/?#]|$)/;
/** The host's tab id grammar; anything else it refuses as `bad_request`. */
const TAB_ID = /^[A-Za-z0-9_-]{1,64}$/;

/** What the address bar sends for what the person typed, or null for
 *  nothing. A web address gets https, this computer's own servers get http,
 *  a path on this computer opens as a file, and anything that is not an
 *  address is searched for. */
export function normalizeAddress(text: string): string | null {
	const typed = text.trim();
	if (typed === "") return null;
	if (TYPED_SCHEME.test(typed)) return typed;
	if (LOCAL_PATH.test(typed)) return `file://${encodeURI(typed)}`;
	if (/\s/.test(typed)) return SEARCH_URL + encodeURIComponent(typed);
	if (LOOPBACK.test(typed)) return `http://${typed}`;
	if (HOST.test(typed) || IPV4.test(typed)) return `https://${typed}`;
	return SEARCH_URL + encodeURIComponent(typed);
}

/** The browser tab a chat drives, or null. A chat on another computer has
 *  its browser on that computer: its bridged id is not a tab id here. */
export function tabIdFor(sessionId: string | null): string | null {
	return sessionId !== null && TAB_ID.test(sessionId) ? sessionId : null;
}

/** The model opening this chat's page for the first time brings the panel
 *  up on Browser; the person's own browsing, or another chat's, does not. */
export function shouldAutoOpen(event: BrowserTabEvent, currentTab: string | null): boolean {
	return event.opened_by === "model" && !event.closed && currentTab !== null && event.tab === currentTab;
}

function parseTab(raw: unknown): BrowserTab | null {
	if (typeof raw !== "object" || raw === null) return null;
	const p = raw as Record<string, unknown>;
	if (typeof p.tab !== "string") return null;
	return {
		tab: p.tab,
		url: typeof p.url === "string" ? p.url : "",
		title: typeof p.title === "string" ? p.title : "",
		loading: p.loading === true,
		window: typeof p.window === "string" ? p.window : null,
		stopped: p.stopped === true,
		downloads: Array.isArray(p.downloads)
			? p.downloads.filter((path): path is string => typeof path === "string")
			: [],
	};
}

export function parseTabEvent(raw: unknown): BrowserTabEvent | null {
	const tab = parseTab(raw);
	if (tab === null) return null;
	const p = raw as Record<string, unknown>;
	const by = p.opened_by === "model" || p.opened_by === "person" ? p.opened_by : null;
	return { ...tab, closed: p.closed === true, opened_by: by };
}

export function applyTabEvent(event: BrowserTabEvent): void {
	if (event.closed) {
		delete browserPanel.tabs[event.tab];
		return;
	}
	const { tab, url, title, loading, window, stopped, downloads } = event;
	browserPanel.tabs[tab] = { tab, url, title, loading, window, stopped, downloads };
}

/** The host said the tab is not open. */
export function dropTab(tab: string): void {
	delete browserPanel.tabs[tab];
}

const tabListeners = new Set<(event: BrowserTabEvent) => void>();
/** Tabs this page has placed, so start-up never parks one of them. */
const placedHere = new Set<string>();

/** Every `browser-tab` event, after the store has applied it. */
export function onTabEvent(listener: (event: BrowserTabEvent) => void): () => void {
	tabListeners.add(listener);
	return () => tabListeners.delete(listener);
}

export function placeTab(tab: string, rect: PlaceRect): Promise<void> {
	placedHere.add(tab);
	return invoke<void>("browser_place", { tab, ...rect });
}

export function parkTab(tab: string): Promise<void> {
	return invoke<void>("browser_park", { tab });
}

function failureText(error: unknown): string {
	if (error === "bad_request") return "That is not an address the browser can open.";
	if (typeof error === "string" && error !== "") return error;
	return "TST Desk's browser didn't answer.";
}

async function command(tab: string, run: () => Promise<void>): Promise<boolean> {
	browserPanel.notice = null;
	try {
		await run();
		return true;
	} catch (error) {
		if (error === "no_tab") dropTab(tab);
		else browserPanel.notice = { tab, text: failureText(error) };
		return false;
	}
}

/** The address bar: open what the person typed in the chat's tab, which the
 *  host creates if it has to. False when nothing was opened. */
export async function openAddress(tab: string, text: string): Promise<boolean> {
	const url = normalizeAddress(text);
	if (url === null) return false;
	return command(tab, async () => invoke<void>("browser_open", { tab, url: await reachable(tab, url) }));
}

export async function goTab(tab: string, action: BrowserAction): Promise<boolean> {
	return command(tab, () => invoke<void>("browser_go", { tab, action }));
}

/** The person's Stop and Resume. The button follows the host's `stopped`
 *  on the next event, not this call, so it never shows a stop that did not
 *  take. */
export async function setTabStopped(tab: string, stopped: boolean): Promise<boolean> {
	return command(tab, () => invoke<void>("browser_stop", { tab, stopped }));
}

async function windowLabel(): Promise<string | null> {
	try {
		const { getCurrentWindow } = await import("@tauri-apps/api/window");
		return getCurrentWindow().label;
	} catch {
		return null;
	}
}

async function loadTabs(touched: ReadonlySet<string>): Promise<void> {
	let raw: unknown;
	try {
		raw = await invoke<unknown>("browser_tabs");
	} catch {
		browserPanel.available = false;
		return;
	}
	browserPanel.available = true;
	const here = browserPanel.windowLabel;
	for (const tab of Array.isArray(raw) ? raw.map(parseTab) : []) {
		// An event since the list was asked for is newer than the list.
		if (tab === null || touched.has(tab.tab)) continue;
		browserPanel.tabs[tab.tab] = tab;
		// Still shown here from before this page loaded (Restart safely
		// reloads it): nothing on this page placed it, and the panel may now
		// be closed, so it would sit over the chat.
		if (here !== null && tab.window === here && !placedHere.has(tab.tab)) void parkTab(tab.tab).catch(() => {});
	}
}

/** Follow the host's tabs for this window's life. `currentTab` is the tab of
 *  the chat this window shows; `openPane` brings up the Browser tab. */
export function startBrowserPanel(deps: {
	currentTab: () => string | null;
	openPane: () => void;
}): () => void {
	if (!isTauri()) return () => {};
	let live = true;
	let unlisten: () => void = () => {};
	const touched = new Set<string>();
	void (async () => {
		browserPanel.windowLabel = await windowLabel();
		try {
			const { listen } = await import("@tauri-apps/api/event");
			const off = await listen<unknown>("browser-tab", ({ payload }) => {
				const event = parseTabEvent(payload);
				if (event === null) return;
				touched.add(event.tab);
				applyTabEvent(event);
				for (const listener of tabListeners) listener(event);
				if (shouldAutoOpen(event, deps.currentTab())) deps.openPane();
			});
			if (!live) {
				off();
				return;
			}
			unlisten = off;
		} catch {
			browserPanel.available = false;
			return;
		}
		await loadTabs(touched);
	})();
	return () => {
		live = false;
		unlisten();
	};
}

/** Reset for tests. */
export function resetBrowserPanel(): void {
	browserPanel.tabs = {};
	browserPanel.available = null;
	browserPanel.windowLabel = null;
	browserPanel.notice = null;
	tabListeners.clear();
	placedHere.clear();
}
