// Narrow-viewport chrome (TD-3701).
//
// One AppShell, not a second mobile product. Below this width the rail and
// inspector hide so the phone is chat + approval. Either pane can be shown
// again; the default is one pane.

/** The width half of the phone layout; `narrowMediaQuery` stays one pixel below. */
export const NARROW_VIEWPORT_PX = 640;

export function isNarrowViewport(width: number): boolean {
  return width < NARROW_VIEWPORT_PX;
}

/** A phone's short side, in px: held sideways it is wider than 640 and got
 *  three columns on a screen 360 high (TD-5528). */
const PHONE_SCREEN_PX = 500;

/** The one-pane layout: a narrow window, or a touch screen too low to be
 *  anything but a phone on its side. The screen's height, not the window's:
 *  the on-screen keyboard makes a tablet's window that low too. The styles
 *  write this query out; keep them in step. */
export function narrowMediaQuery(): string {
  return `(max-width: ${NARROW_VIEWPORT_PX - 1}px), (pointer: coarse) and (max-device-height: ${PHONE_SCREEN_PX - 1}px)`;
}

/** True while one pane shows at a time. */
export function onePane(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia(narrowMediaQuery()).matches;
}

export interface ShellChrome {
  rail: boolean;
  inspector: boolean;
}

/**
 * Which chrome panes to paint.
 * Wide shows both until the user collapses the inspector.
 * Narrow hides both until the user opens one.
 */
export function shellChrome(
  width: number,
  opts: { showRail?: boolean; showInspector?: boolean; inspectorCollapsed?: boolean } = {},
): ShellChrome {
  if (!isNarrowViewport(width)) {
    return { rail: true, inspector: !opts.inspectorCollapsed };
  }
  return {
    rail: Boolean(opts.showRail),
    inspector: Boolean(opts.showInspector),
  };
}
