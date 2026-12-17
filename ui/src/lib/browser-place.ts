// Where TST Desk's browser page sits (TD-5471).
//
// The page is a native view the host draws over the Browser pane's body, and
// it draws above every piece of HTML in the window. So the pane must only show
// it while the body is on screen and nothing HTML (a menu, a dialog, the
// palette) is drawn over the body; anything over it would vanish under the
// page. Everything here is pure or takes its DOM access as an argument, so the
// rules can be tested without a window.

/** The body's rectangle in the window's CSS px, as the host is given it. */
export interface PlaceRect {
	x: number;
	y: number;
	width: number;
	height: number;
}

/** How often the covered check runs with nothing else prompting it: a menu
 *  opened by CSS alone (hover) changes no DOM a MutationObserver would see. */
export const COVER_CHECK_MS = 500;

/** Marks HTML that may sit over the page without parking it: the toast stack.
 *  A toast comes and goes on its own and is no reason to hide the page. */
export const COVER_IGNORE_ATTR = "data-browser-ignore";

/** Corners are sampled this far in: the More menu drops from the pane's top
 *  right and can miss every interior point on a large window. */
const CORNER_INSET_PX = 24;

/** Round each edge, not the size, so two neighbours never open a 1px gap. A
 *  body with no area (its pane is closed or `display: none`) has no place. */
export function placementRect(rect: {
	left: number;
	top: number;
	width: number;
	height: number;
}): PlaceRect | null {
	const x = Math.round(rect.left);
	const y = Math.round(rect.top);
	const width = Math.round(rect.left + rect.width) - x;
	const height = Math.round(rect.top + rect.height) - y;
	if (width <= 0 || height <= 0) return null;
	return { x, y, width, height };
}

export function sameRect(a: PlaceRect, b: PlaceRect): boolean {
	return a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height;
}

/** The points the covered check looks at: the centre, the four points at
 *  20%/80%, and the four corners just inside the edge. */
export function coverPoints(rect: PlaceRect): Array<[number, number]> {
	const at = (fx: number, fy: number): [number, number] => [
		rect.x + rect.width * fx,
		rect.y + rect.height * fy,
	];
	const inset = Math.min(CORNER_INSET_PX, rect.width / 2, rect.height / 2);
	const left = rect.x + inset;
	const right = rect.x + rect.width - inset;
	const top = rect.y + inset;
	const bottom = rect.y + rect.height - inset;
	return [
		at(0.5, 0.5),
		at(0.2, 0.2),
		at(0.8, 0.2),
		at(0.2, 0.8),
		at(0.8, 0.8),
		[left, top],
		[right, top],
		[left, bottom],
		[right, bottom],
	];
}

/** True when, at any sample point, the topmost element that counts is not
 *  the body or inside it. `stackAt` is `document.elementsFromPoint`. */
export function isCovered(
	body: Element,
	rect: PlaceRect,
	stackAt: (x: number, y: number) => readonly Element[],
): boolean {
	return coverPoints(rect).some(([x, y]) => {
		const top = stackAt(x, y).find((el) => el.closest(`[${COVER_IGNORE_ATTR}]`) === null);
		return top === undefined || !body.contains(top);
	});
}

/** The host commands the placer drives. A rejection is the host's error. */
export interface PlaceCommands {
	place(tab: string, rect: PlaceRect): Promise<void>;
	park(tab: string): Promise<void>;
	/** The host said the tab is not open. */
	gone(tab: string): void;
}

export interface Placer {
	/** Show `want`, or park what this pane shows when it is null. */
	show(want: { tab: string; rect: PlaceRect } | null): void;
	/** The host may have moved the page itself: place it again next time. */
	forget(): void;
	/** A `browser-tab` event: true when it means the page this pane shows is
	 *  no longer here, so the caller should check again soon. */
	hostMoved(tab: string, shownIn: string | null, here: string | null): boolean;
	/** Resolves once every command sent so far has finished. */
	settled(): Promise<void>;
}

/** Tracks what this pane last showed, so an unchanged rectangle costs no
 *  call. Commands go out one at a time, in order: a late place landing after
 *  a park would put the page back over a dialog. */
export function createPlacer(commands: PlaceCommands): Placer {
	// `rect: null` means the page may be shown but where is unknown.
	let shown: { tab: string; rect: PlaceRect | null } | null = null;
	let queue: Promise<void> = Promise.resolve();

	function send(run: () => Promise<void>, failed: (error: unknown) => void = () => {}): void {
		queue = queue.then(run).catch(failed);
	}

	return {
		show(want) {
			if (shown !== null && (want === null || want.tab !== shown.tab)) {
				const tab = shown.tab;
				shown = null;
				send(() => commands.park(tab));
			}
			if (want === null) return;
			if (shown !== null && shown.rect !== null && sameRect(shown.rect, want.rect)) return;
			const entry = { tab: want.tab, rect: want.rect as PlaceRect | null };
			shown = entry;
			send(
				() => commands.place(want.tab, want.rect),
				(error) => {
					if (error === "no_tab") {
						if (shown === entry) shown = null;
						commands.gone(want.tab);
					} else if (shown === entry) {
						entry.rect = null;
					}
				},
			);
		},
		forget() {
			if (shown !== null) shown.rect = null;
		},
		hostMoved(tab, shownIn, here) {
			if (shown === null || shown.tab !== tab) return false;
			if (here !== null && shownIn === here) return false;
			shown.rect = null;
			return true;
		},
		settled() {
			return queue;
		},
	};
}

/** Runs `run` at most once per animation frame, however often it is asked. */
export function frameGate(
	run: () => void,
	request: (callback: () => void) => number = (callback) => requestAnimationFrame(callback),
	cancel: (id: number) => void = (id) => cancelAnimationFrame(id),
): { schedule(): void; cancel(): void } {
	let pending: number | null = null;
	return {
		schedule() {
			if (pending !== null) return;
			pending = request(() => {
				pending = null;
				run();
			});
		},
		cancel() {
			if (pending !== null) cancel(pending);
			pending = null;
		},
	};
}
