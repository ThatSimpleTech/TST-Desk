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
// mid-turn. Only a scroll that moved up and left the bottom, a wheel turned up,
// or a finger drawing the chat down, unpins. Coming down to the bottom pins
// again; a step up that still ends near it does not, or a slow trackpad would
// be pulled back at every step. While pinned, any growth of the
// content (text, thinking, tool calls, notes, a row measured late) scrolls to
// the bottom, so "Jump to latest" lands there and stays.
//
// Two fingers resting on a trackpad move the chat a few px, and that lets go
// too. So a message sent from within reach of the end takes hold of it again,
// and so does a key that goes to the end. A wheel or a finger inside a box that
// scrolls by itself is not a move of the chat, until that box is at its top.
//
// TD-5521: a scroll that moved up is the browser's own when the chat or its
// content changed size since the last look: at the end of a turn the chat gets
// taller and the reply shorter and longer in one step, and the browser fits
// the scroll in the middle of it. That one follows; the reader's next unpins.
//
// Nor does the browser take hold of the end for the reader: thinking that folds
// up can end the chat above where they were, and the view goes up with it. They
// are left there, and the answer grows below. And in a window that gets
// narrower the text wraps anew: a reader who had moved a few px stays those few
// px from the end, or they would have lost it without having moved.

export const BOTTOM_THRESHOLD_PX = 48;

/** How far up the scroll must move to count as the reader's, in px. */
const UP_MOVE_PX = 1;

/** How far down a finger must draw to count as scrolling up, in px: more than
 *  a tap that slips. */
const FINGER_MOVE_PX = 8;

/** How long rows are measured anew after the chat got another width, in ms:
 *  20 ms as a rule, 850 on a processor eight times slower. */
const REWRAP_MS = 2000;

export interface WheelLike {
  readonly deltaY: number;
  readonly target: unknown;
}

export interface TouchLike {
  readonly target: unknown;
  readonly touches: ArrayLike<{ readonly clientX: number; readonly clientY: number }>;
}

export interface ScrollContainerLike {
  scrollTop: number;
  readonly clientHeight: number;
  readonly scrollHeight: number;
  readonly clientWidth?: number;
  addEventListener(type: "scroll", listener: () => void, options?: { passive?: boolean }): void;
  addEventListener(
    type: "wheel",
    listener: (event: WheelLike) => void,
    options?: { passive?: boolean },
  ): void;
  addEventListener(
    type: "touchstart" | "touchmove",
    listener: (event: TouchLike) => void,
    options?: { passive?: boolean },
  ): void;
  removeEventListener(type: "scroll", listener: () => void): void;
  removeEventListener(type: "wheel", listener: (event: WheelLike) => void): void;
  removeEventListener(
    type: "touchstart" | "touchmove",
    listener: (event: TouchLike) => void,
  ): void;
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
  /** A key takes the chat to *top*. Down to the end takes hold of it, also
   *  when the chat stands there already and nothing moves. */
  keyTo(top: number): void;
  /** The person sent a message: near the end, the chat follows again. */
  messageSent(): void;
  destroy(): void;
}

export function createAutoScroll(
  container: ScrollContainerLike,
  observeContent?: ObserveContent,
  scrollsInside: (target: unknown) => boolean = () => false,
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
  let lastWidth = container.clientWidth;
  let rewrapped = -REWRAP_MS;
  // How far a reader who scrolled up is from the end, in px. New content adds
  // to it; the room a long message takes while it is typed does not.
  let away = 0;
  // Where the finger turned to draw down the screen.
  let finger = { x: 0, y: 0 };
  // The last wheel up or finger was on a box that scrolls by itself.
  let inside = false;

  function scrollable(): boolean {
    return container.scrollHeight - container.clientHeight > BOTTOM_THRESHOLD_PX;
  }

  function look(): void {
    lastTop = container.scrollTop;
    lastView = container.clientHeight;
    lastFull = container.scrollHeight;
    away = lastFull - lastTop - lastView;
  }

  /** The text is wrapping anew under a reader who is a few px from the end. */
  function rewraps(): boolean {
    if (container.clientWidth !== lastWidth) rewrapped = performance.now();
    lastWidth = container.clientWidth;
    return !pinnedState.pinned && away <= BOTTOM_THRESHOLD_PX && performance.now() - rewrapped < REWRAP_MS;
  }

  function keepAway(): void {
    const px = away;
    container.scrollTop = container.scrollHeight - container.clientHeight - px;
    look();
    away = px;
  }

  function toBottom(): void {
    container.scrollTop = container.scrollHeight;
    look();
  }

  function onScroll(): void {
    if (rewraps()) return keepAway();
    const top = container.scrollTop;
    const resized = container.clientHeight !== lastView || container.scrollHeight !== lastFull;
    if (isAtBottom(top, container.clientHeight, container.scrollHeight)) {
      // Down to the bottom, or all of it is in view now.
      const atEnd = isAtBottom(top, container.clientHeight, container.scrollHeight, 1);
      if (top > lastTop || !scrollable()) pinnedState.pinned = true;
      // That box came to its top, so it was the chat that moved.
      else if (top < lastTop && inside && !resized && !atEnd) pinnedState.pinned = false;
    } else if (top < lastTop - UP_MOVE_PX) {
      if (pinnedState.pinned && resized) return toBottom();
      pinnedState.pinned = false;
    }
    look();
  }

  function onWheel(event: WheelLike): void {
    rewrapped = -REWRAP_MS; // the reader moves
    // Turning the wheel up is the reader's intent to look back, even a nudge
    // that stays inside the bottom threshold, which would otherwise be
    // pulled straight back down by the next delta.
    if (event.deltaY >= 0 || !scrollable()) return;
    inside = scrollsInside(event.target);
    if (!inside) pinnedState.pinned = false;
  }

  function onTouchStart(event: TouchLike): void {
    finger = { x: event.touches[0].clientX, y: event.touches[0].clientY };
    inside = scrollsInside(event.target);
  }

  // The scroll a finger makes is reported a frame later, and by then a reply
  // being written has taken the chat back to the bottom; so the finger's own
  // move lets go, as the wheel's does. A finger drawn across moves a wide
  // block, not the chat.
  function onTouchMove(event: TouchLike): void {
    rewrapped = -REWRAP_MS;
    const { clientX: x, clientY: y } = event.touches[0];
    if (y < finger.y) finger = { x, y };
    const down = y - finger.y;
    if (down <= FINGER_MOVE_PX || down <= Math.abs(x - finger.x)) return;
    // Drawn up first, it moved the box, which now has room to go back.
    inside ||= scrollsInside(event.target);
    if (scrollable() && !inside) pinnedState.pinned = false;
  }

  function onGrow(): void {
    if (pinnedState.pinned) return toBottom();
    if (rewraps()) return keepAway();
    away += container.scrollHeight - lastFull;
    lastFull = container.scrollHeight;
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
      rewrapped = -REWRAP_MS;
      if (!isAtBottom(top, container.clientHeight, container.scrollHeight)) self.pinned = false;
    },
    keyTo(top: number) {
      self.leaveFor(top);
      const atEnd = isAtBottom(top, container.clientHeight, container.scrollHeight);
      if (atEnd && top >= container.scrollTop) self.pinned = true;
    },
    messageSent() {
      if (away <= BOTTOM_THRESHOLD_PX) self.jumpToLatest();
    },
    destroy() {
      container.removeEventListener("scroll", onScroll);
      container.removeEventListener("wheel", onWheel);
      container.removeEventListener("touchstart", onTouchStart);
      container.removeEventListener("touchmove", onTouchMove);
      stopObserving();
    },
  };

  container.addEventListener("scroll", onScroll, { passive: true });
  container.addEventListener("wheel", onWheel, { passive: true });
  container.addEventListener("touchstart", onTouchStart, { passive: true });
  container.addEventListener("touchmove", onTouchMove, { passive: true });
  const stopObserving = observeContent?.(onGrow) ?? (() => {});
  return self;
}

/** Whether a wheel or a finger that goes up on something in *container* moves a
 *  box in there that scrolls by itself, such as a long error. One that is at its
 *  top leaves the move to the container. */
export function innerScroll(container: Element): (target: unknown) => boolean {
  return (target) => {
    let el = target instanceof Element ? target : null;
    for (; el !== null && el !== container; el = el.parentElement) {
      if (el.scrollTop > 0 && /auto|scroll/.test(getComputedStyle(el).overflowY)) return true;
    }
    return false;
  };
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
