// Auto-scroll logic (TD-1004, TD-5469).
//
// DOM-free so it is unit-testable in node. `pinned` is reactive because it is
// backed by `$state` inside the factory, which is why this file is a
// `.svelte.ts` module. A plain rune-free object wrapped in the pane's `$state`
// does NOT work: the factory's methods close over the raw target and mutate it
// directly, bypassing the proxy, so the jump button's `!auto.pinned` read never
// re-runs and the button never appears.
//
// TD-5469: the chat follows the model as it works, and only the reader stops
// that. A scroll event alone does not unpin: the list's own scrolls, and rows
// measured after a scroll, move or grow the content with no one touching it,
// and judging every event by "at the bottom now?" let those unpin the chat
// mid-turn. Only a scroll that moved up and left the bottom, or a wheel turned
// up, unpins. Reaching the bottom pins again. While pinned, any growth of the
// content (text, thinking, tool calls, notes, a row measured late) scrolls to
// the bottom, so "Jump to latest" lands there and stays.
//
// TD-5521: a scroll that moved up is the browser's own when the chat or its
// content changed size since the last look: at the end of a turn the chat gets
// taller and the reply shorter and longer in one step, and the browser fits
// the scroll in the middle of it. That one follows; the reader's next unpins.

export const BOTTOM_THRESHOLD_PX = 48;

/** How far up the scroll must move to count as the reader's, in px. */
const UP_MOVE_PX = 1;

export interface WheelLike {
  readonly deltaY: number;
}

export interface ScrollContainerLike {
  scrollTop: number;
  readonly clientHeight: number;
  readonly scrollHeight: number;
  addEventListener(type: "scroll", listener: () => void, options?: { passive?: boolean }): void;
  addEventListener(
    type: "wheel",
    listener: (event: WheelLike) => void,
    options?: { passive?: boolean },
  ): void;
  removeEventListener(type: "scroll", listener: () => void): void;
  removeEventListener(type: "wheel", listener: (event: WheelLike) => void): void;
}

/** Calls *onGrow* whenever the watched size changes; returns the undo. */
export type ObserveContent = (onGrow: () => void) => () => void;

export function isAtBottom(
  scrollTop: number,
  clientHeight: number,
  scrollHeight: number,
  threshold: number = BOTTOM_THRESHOLD_PX,
): boolean {
  return scrollHeight - (scrollTop + clientHeight) <= threshold;
}

export interface AutoScroll {
  pinned: boolean;
  /** Scroll to the bottom, but only while the reader hasn't scrolled up. */
  maybeFollow(): void;
  /** Reader-driven: re-pin and scroll to the bottom; growth keeps it there. */
  jumpToLatest(): void;
  /** Reader-driven: the chat is about to go to *top*. Unless that is the end,
   *  it lets go now: the rows drawn there change the content's size, and the
   *  scroll that got it there would read as the browser's own. */
  leaveFor(top: number): void;
  destroy(): void;
}

export function createAutoScroll(
  container: ScrollContainerLike,
  observeContent?: ObserveContent,
): AutoScroll {
  // Backed by $state so `pinned` is reactive within this module; the factory's
  // own methods read/write it through `self.pinned` (the getter below), which
  // is what keeps the jump-to-latest button reactive.
  const pinnedState = $state({ pinned: true });
  // The list opens at the bottom, so a first scroll that sits higher is the
  // reader having moved up from there.
  let lastTop = Math.max(0, container.scrollHeight - container.clientHeight);
  let lastView = container.clientHeight;
  let lastFull = container.scrollHeight;

  function scrollable(): boolean {
    return container.scrollHeight - container.clientHeight > BOTTOM_THRESHOLD_PX;
  }

  function look(): void {
    lastTop = container.scrollTop;
    lastView = container.clientHeight;
    lastFull = container.scrollHeight;
  }

  function toBottom(): void {
    container.scrollTop = container.scrollHeight;
    look();
  }

  function onScroll(): void {
    const top = container.scrollTop;
    const resized = container.clientHeight !== lastView || container.scrollHeight !== lastFull;
    if (isAtBottom(top, container.clientHeight, container.scrollHeight)) {
      pinnedState.pinned = true;
    } else if (top < lastTop - UP_MOVE_PX) {
      if (pinnedState.pinned && resized) return toBottom();
      pinnedState.pinned = false;
    }
    look();
  }

  function onWheel(event: WheelLike): void {
    // Turning the wheel up is the reader's intent to look back, even a nudge
    // that stays inside the bottom threshold, which would otherwise be
    // pulled straight back down by the next delta.
    if (event.deltaY < 0 && scrollable()) pinnedState.pinned = false;
  }

  function onGrow(): void {
    if (pinnedState.pinned) toBottom();
  }

  const self: AutoScroll = {
    get pinned() {
      return pinnedState.pinned;
    },
    set pinned(v: boolean) {
      pinnedState.pinned = v;
    },
    maybeFollow() {
      if (self.pinned) toBottom();
    },
    jumpToLatest() {
      self.pinned = true;
      toBottom();
    },
    leaveFor(top: number) {
      if (!isAtBottom(top, container.clientHeight, container.scrollHeight)) self.pinned = false;
    },
    destroy() {
      container.removeEventListener("scroll", onScroll);
      container.removeEventListener("wheel", onWheel);
      stopObserving();
    },
  };

  container.addEventListener("scroll", onScroll, { passive: true });
  container.addEventListener("wheel", onWheel, { passive: true });
  const stopObserving = observeContent?.(onGrow) ?? (() => {});
  return self;
}

/** Watches the elements' sizes with ResizeObserver, where the platform has it. */
export function observeSize(...elements: (Element | null)[]): ObserveContent | undefined {
  const watched = elements.filter((element) => element !== null);
  if (watched.length === 0 || typeof ResizeObserver === "undefined") return undefined;
  return (onGrow) => {
    const observer = new ResizeObserver(() => onGrow());
    for (const element of watched) observer.observe(element);
    return () => observer.disconnect();
  };
}
