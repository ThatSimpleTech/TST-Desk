// Pure session-rail resize logic: clamping, persistence. DOM-free so it is
// unit-testable in the node vitest environment. The rail is a fixed-position
// column (unlike the leftover-width SplitPane), so the unit is pixels.
import { MIN_LEFT_PX, MIN_RIGHT_PX, type KVStorage } from "./splitpane";

export const COLLAPSED_RAIL_PX = 48;
/** Dragging narrower than this snaps the rail into the 48px icon strip;
 *  dragging wider from collapsed expands it back out. */
export const COLLAPSE_THRESHOLD_PX = 112;
export const MIN_RAIL_PX = 160;
/** Matches the rail's CSS default (`flex: 0 0 260px`). */
export const DEFAULT_RAIL_PX = 260;
export const RAIL_KEYBOARD_STEP_PX = 16;
export const RAIL_STORAGE_KEY = "tstd-desktop.sessionRail.widthPx";

/** Widest the rail may be in a viewport of this width, leaving the chat
 *  (and the inspector when open) their split-pane minima. */
export function railMaxPx(viewportWidth: number, rightPaneOpen = true): number {
	if (!(viewportWidth > 0)) return MIN_RAIL_PX;
	const reserved = rightPaneOpen ? MIN_LEFT_PX + MIN_RIGHT_PX : MIN_LEFT_PX;
	return Math.max(MIN_RAIL_PX, viewportWidth - reserved);
}

export function clampRailPx(px: number, maxPx?: number): number {
	if (!Number.isFinite(px)) return DEFAULT_RAIL_PX;
	const max =
		maxPx !== undefined && Number.isFinite(maxPx) ? Math.max(MIN_RAIL_PX, maxPx) : Number.POSITIVE_INFINITY;
	return Math.min(max, Math.max(MIN_RAIL_PX, px));
}

export interface RailDragResult {
	collapsed: boolean;
	widthPx: number;
}

/** Resolve a pointer drag distance from the rail's left edge into either
 *  collapsed icon-only mode or a clamped expanded pixel width. */
export function resolveRailDrag(pointerWidthPx: number, maxPx?: number): RailDragResult {
	if (!Number.isFinite(pointerWidthPx)) {
		return { collapsed: false, widthPx: clampRailPx(DEFAULT_RAIL_PX, maxPx) };
	}
	if (pointerWidthPx < COLLAPSE_THRESHOLD_PX) {
		return { collapsed: true, widthPx: COLLAPSED_RAIL_PX };
	}
	return { collapsed: false, widthPx: clampRailPx(pointerWidthPx, maxPx) };
}

export function readPersistedRailPx(storage: KVStorage): number {
	const raw = storage.getItem(RAIL_STORAGE_KEY);
	if (raw === null || raw.trim() === "") return DEFAULT_RAIL_PX;
	// Number() yields NaN for corrupt values; clampRailPx normalizes those
	// to the default. A huge stored width is kept — the layout path caps it
	// against the live viewport so a wide preference survives a shrink.
	return clampRailPx(Number(raw));
}

export function writePersistedRailPx(storage: KVStorage, px: number): void {
	storage.setItem(RAIL_STORAGE_KEY, String(clampRailPx(px)));
}
