// Auto-scroll behavior tests (TD-1004, TD-5469). Node environment with a fake
// container: the logic under test is threshold math and pin/follow/jump
// transitions, which are DOM-free by design. The fake clamps scrollTop the
// way a browser does, so "scroll to the bottom" lands at scrollHeight minus
// clientHeight.

import { describe, it, expect, vi } from "vitest";
import {
  BOTTOM_THRESHOLD_PX,
  createAutoScroll,
  isAtBottom,
  observeSize,
  type ObserveContent,
  type ScrollContainerLike,
  type TouchLike,
  type WheelLike,
} from "./autoscroll.svelte";

interface FakeContainer extends ScrollContainerLike {
  fireScroll(): void;
  /** Turned over the chat, or over *target* in it. */
  wheel(deltaY: number, target?: unknown): void;
  /** A finger put down, then drawn through *points* ([across, down] in px);
   *  a name among them is what it was put down on. */
  finger(...points: ([number, number] | string)[]): void;
  listenerCount(): number;
  setScrollHeight(value: number): void;
  setClientHeight(value: number): void;
  setClientWidth(value: number): void;
}

function fakeContainer(options: { scrollTop?: number; scrollHeight?: number } = {}): FakeContainer {
  let scrollListener: (() => void) | null = null;
  let wheelListener: ((event: WheelLike) => void) | null = null;
  const touchListeners = new Map<string, (event: TouchLike) => void>();
  let contentHeight = options.scrollHeight ?? 1000;
  let clientHeight = 500;
  let clientWidth = 800;
  let top = 0;
  const clamp = (value: number) => Math.max(0, Math.min(value, contentHeight - clientHeight));
  const fake = {
    get scrollTop() {
      return top;
    },
    set scrollTop(value: number) {
      top = clamp(value);
    },
    get clientHeight() {
      return clientHeight;
    },
    get scrollHeight() {
      return contentHeight;
    },
    get clientWidth() {
      return clientWidth;
    },
    setClientWidth(value: number) {
      clientWidth = value;
    },
    setScrollHeight(value: number) {
      contentHeight = value;
      top = clamp(top);
    },
    setClientHeight(value: number) {
      clientHeight = value;
      top = clamp(top);
    },
    addEventListener(type: string, fn: unknown) {
      if (type === "scroll") scrollListener = fn as () => void;
      else if (type === "wheel") wheelListener = fn as (event: WheelLike) => void;
      else touchListeners.set(type, fn as (event: TouchLike) => void);
    },
    removeEventListener(type: string, fn: unknown) {
      if (type === "scroll" && scrollListener === fn) scrollListener = null;
      if (type === "wheel" && wheelListener === fn) wheelListener = null;
      if (touchListeners.get(type) === fn) touchListeners.delete(type);
    },
    fireScroll() {
      scrollListener?.();
    },
    wheel(deltaY: number, target: unknown = null) {
      wheelListener?.({ deltaY, target });
    },
    finger(...points: ([number, number] | string)[]) {
      const target = points.find((point) => typeof point === "string") ?? null;
      points
        .filter((point) => typeof point !== "string")
        .forEach(([x, y], n) =>
          touchListeners.get(n === 0 ? "touchstart" : "touchmove")?.({
            touches: [{ clientX: x, clientY: y }],
            target,
          }),
        );
    },
    listenerCount() {
      return (
        (scrollListener === null ? 0 : 1) + (wheelListener === null ? 0 : 1) + touchListeners.size
      );
    },
  } as FakeContainer;
  fake.scrollTop = options.scrollTop ?? 0;
  return fake;
}

/** A content observer the test drives: `grow()` is a ResizeObserver callback. */
function fakeObserver(): { observe: ObserveContent; grow(): void; observing(): boolean } {
  let callback: (() => void) | null = null;
  return {
    observe(onGrow) {
      callback = onGrow;
      return () => {
        callback = null;
      };
    },
    grow() {
      callback?.();
    },
    observing() {
      return callback !== null;
    },
  };
}

describe("isAtBottom", () => {
  it("is true at and near the bottom, false further up", () => {
    expect(isAtBottom(500, 500, 1000)).toBe(true); // exactly bottom
    expect(isAtBottom(500 + 500 - BOTTOM_THRESHOLD_PX, 500, 1000)).toBe(true); // threshold edge
    expect(isAtBottom(400, 500, 1000)).toBe(false); // 100px up
  });

  it("honors a custom threshold", () => {
    expect(isAtBottom(400, 500, 1000, 120)).toBe(true);
  });
});

describe("createAutoScroll", () => {
  it("follows new content while pinned", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    c.fireScroll(); // the reader sits at the bottom
    expect(auto.pinned).toBe(true);
    c.setScrollHeight(1200); // new content arrives
    auto.maybeFollow();
    expect(c.scrollTop).toBe(700);
  });

  it("stops following once the reader scrolls up", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    c.fireScroll();
    expect(auto.pinned).toBe(true);
    c.scrollTop = 200; // the reader scrolls up to read
    c.fireScroll();
    expect(auto.pinned).toBe(false);
    c.setScrollHeight(1500);
    auto.maybeFollow();
    expect(c.scrollTop).toBe(200); // the view stays where the reader put it
  });

  it("jumpToLatest re-pins and scrolls to the bottom", () => {
    const c = fakeContainer({ scrollTop: 100 });
    const auto = createAutoScroll(c);
    c.fireScroll();
    expect(auto.pinned).toBe(false);
    auto.jumpToLatest();
    expect(auto.pinned).toBe(true);
    expect(c.scrollTop).toBe(500);
    c.setScrollHeight(1400);
    auto.maybeFollow();
    expect(c.scrollTop).toBe(900); // following resumes after the jump
  });

  it("a jump up the chat lets go of the end, though rows are measured on the way", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    auto.leaveFor(100);
    c.scrollTop = 100;
    c.setScrollHeight(1300);
    c.fireScroll();
    expect(auto.pinned).toBe(false);
    expect(c.scrollTop).toBe(100);
    auto.destroy();
  });

  it("a jump to what the end already shows does not", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    auto.leaveFor(490);
    expect(auto.pinned).toBe(true);
    auto.destroy();
  });

  it("destroy removes its listeners and stops watching the content", () => {
    const c = fakeContainer();
    const content = fakeObserver();
    const auto = createAutoScroll(c, content.observe);
    expect(c.listenerCount()).toBe(4);
    expect(content.observing()).toBe(true);
    auto.destroy();
    expect(c.listenerCount()).toBe(0);
    expect(content.observing()).toBe(false);
  });
});

describe("only the reader unpins (TD-5469)", () => {
  it("a follow scroll judged after more content arrived does not unpin", () => {
    // The bug: the list scrolls to the bottom, a row is measured taller
    // before the scroll event is handled, and the event saw "not at the
    // bottom" and unpinned the chat with no one touching it.
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    c.setScrollHeight(1200);
    auto.maybeFollow(); // scrollTop 700
    c.setScrollHeight(1400); // a row measured taller, before the event
    c.fireScroll();
    expect(auto.pinned).toBe(true);
    auto.maybeFollow();
    expect(c.scrollTop).toBe(900);
  });

  it("content growing under a pinned reader keeps it at the bottom", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const content = fakeObserver();
    const auto = createAutoScroll(c, content.observe);
    // Thinking, a tool call or a note: no text change, only height.
    c.setScrollHeight(1600);
    content.grow();
    expect(c.scrollTop).toBe(1100);
    expect(auto.pinned).toBe(true);
  });

  it("content growing under a reader who scrolled up leaves the view alone", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const content = fakeObserver();
    const auto = createAutoScroll(c, content.observe);
    c.scrollTop = 100;
    c.fireScroll();
    expect(auto.pinned).toBe(false);
    c.setScrollHeight(1600);
    content.grow();
    expect(c.scrollTop).toBe(100);
  });

  it("Jump to latest stays at the bottom while late rows are measured", () => {
    const c = fakeContainer({ scrollTop: 100, scrollHeight: 3000 });
    const content = fakeObserver();
    const auto = createAutoScroll(c, content.observe);
    c.fireScroll();
    expect(auto.pinned).toBe(false);
    auto.jumpToLatest();
    expect(c.scrollTop).toBe(2500);
    // The rows near the bottom were estimated; measuring makes them taller,
    // one after another, and each scroll event arrives late.
    for (const height of [3300, 3700, 3900]) {
      c.setScrollHeight(height);
      c.fireScroll();
      content.grow();
    }
    expect(auto.pinned).toBe(true);
    expect(c.scrollTop).toBe(3400);
  });

  it("a wheel turned up unpins, even a nudge inside the bottom threshold", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    c.wheel(-20);
    expect(auto.pinned).toBe(false);
    c.setScrollHeight(1200);
    auto.maybeFollow();
    expect(c.scrollTop).toBe(500);
  });

  it("a wheel turned down does not unpin", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    c.wheel(40);
    expect(auto.pinned).toBe(true);
  });

  it("a wheel on a chat too short to scroll does not unpin", () => {
    const c = fakeContainer({ scrollTop: 0, scrollHeight: 520 });
    const auto = createAutoScroll(c);
    c.wheel(-40);
    expect(auto.pinned).toBe(true);
  });

  it("a wheel or a finger inside a box that scrolls by itself is that box's", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c, undefined, (target) => target === "box");
    c.wheel(-40, "box");
    c.finger([150, 200], [150, 260], "box");
    expect(auto.pinned).toBe(true);
    // It came to its top, and the browser moves the chat instead.
    c.scrollTop = 460;
    c.fireScroll();
    expect(auto.pinned).toBe(false);
  });

  it("a finger that first moved such a box on, then back, is that box's", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const at = [false, true];
    const auto = createAutoScroll(c, undefined, () => at.shift() ?? true);
    c.finger([150, 200], [150, 140], [150, 190], "box");
    expect(auto.pinned).toBe(true);
  });

  it("scrolling back down to the bottom pins again", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const content = fakeObserver();
    const auto = createAutoScroll(c, content.observe);
    c.scrollTop = 100;
    c.fireScroll();
    expect(auto.pinned).toBe(false);
    c.scrollTop = 480; // within the threshold of the bottom
    c.fireScroll();
    expect(auto.pinned).toBe(true);
    c.setScrollHeight(1300);
    content.grow();
    expect(c.scrollTop).toBe(800);
  });

  it("small steps up from the bottom stay the reader's, though each ends near it", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    c.scrollTop = 500;
    c.fireScroll();
    for (const top of [496, 492, 488]) {
      c.wheel(-4);
      c.scrollTop = top;
      c.fireScroll();
      expect(auto.pinned).toBe(false);
    }
    c.setScrollHeight(1040);
    auto.maybeFollow();
    expect(c.scrollTop).toBe(488);
  });

  it("the last scroll of the follow, heard after the wheel turned, does not pin again", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    auto.maybeFollow();
    c.wheel(-100);
    c.fireScroll();
    expect(auto.pinned).toBe(false);
  });

  it("a finger drawing the chat down unpins before its scroll is reported", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    c.finger([100, 200], [100, 206], [101, 212]);
    expect(auto.pinned).toBe(false);
    c.setScrollHeight(1200);
    auto.maybeFollow();
    expect(c.scrollTop).toBe(500);
  });

  it("measured from where the finger turned, not from where it was put down", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    c.finger([100, 200], [100, 150], [100, 165]);
    expect(auto.pinned).toBe(false);
  });

  it("a finger that slips on a tap, is drawn up, or is drawn across does not", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    c.finger([100, 200], [101, 204]);
    c.finger([100, 200], [100, 120]);
    c.finger([100, 200], [160, 212]);
    expect(auto.pinned).toBe(true);
  });

  it("nor one on a chat too short to scroll", () => {
    const c = fakeContainer({ scrollTop: 0, scrollHeight: 520 });
    const auto = createAutoScroll(c);
    c.finger([100, 200], [100, 300]);
    expect(auto.pinned).toBe(true);
  });

  // This held the opposite, against "a view that only moves up never pins
  // again": thinking that folded took a reader who had scrolled up along.
  it("content that shrinks to the view of a reader who had scrolled up leaves them there", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const content = fakeObserver();
    const auto = createAutoScroll(c, content.observe);
    c.scrollTop = 300;
    c.fireScroll();
    expect(auto.pinned).toBe(false);
    c.setScrollHeight(700);
    c.fireScroll();
    expect(auto.pinned).toBe(false);
    c.setScrollHeight(900); // the answer
    content.grow();
    expect(c.scrollTop).toBe(200);
  });

  it("content that shrinks until all of it is in view pins again", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    c.scrollTop = 300;
    c.fireScroll();
    c.setScrollHeight(400);
    c.fireScroll();
    expect(auto.pinned).toBe(true);
  });

  it("content that shrinks under a pinned reader keeps it pinned", () => {
    // A fold closing when its step ends: the browser clamps scrollTop down.
    const c = fakeContainer({ scrollTop: 500, scrollHeight: 1000 });
    const auto = createAutoScroll(c);
    c.setScrollHeight(800);
    c.fireScroll();
    expect(auto.pinned).toBe(true);
  });
});

// TD-5521: the end of a turn takes the box under the chat away, folds the
// reply's notes and adds how the job ended, all in one step. The browser moves
// the scroll up to fit in the middle of it, and its event comes after the rest.
describe("the browser's own move up does not unpin (TD-5521)", () => {
  function pinnedAtTheEnd() {
    const c = fakeContainer({ scrollTop: 500, scrollHeight: 1000 });
    const content = fakeObserver();
    const auto = createAutoScroll(c, content.observe);
    auto.maybeFollow();
    return { c, content, auto };
  }

  it("when the chat gets taller and the reply longer at once", () => {
    const { c, auto } = pinnedAtTheEnd();
    c.setClientHeight(560);
    expect(c.scrollTop).toBe(440);
    c.setScrollHeight(1106);
    c.fireScroll();
    expect(auto.pinned).toBe(true);
    expect(c.scrollTop).toBe(546);
  });

  it("when notes fold and a longer card takes their place", () => {
    const { c, auto } = pinnedAtTheEnd();
    c.setScrollHeight(970);
    c.setScrollHeight(1100);
    c.fireScroll();
    expect(auto.pinned).toBe(true);
    expect(c.scrollTop).toBe(600);
  });

  it("and the reader's next move up still does", () => {
    const { c, auto } = pinnedAtTheEnd();
    c.setClientHeight(560);
    c.setScrollHeight(1106);
    c.fireScroll();
    c.scrollTop = 400;
    c.fireScroll();
    expect(auto.pinned).toBe(false);
    expect(c.scrollTop).toBe(400);
  });

  it("nor does it pull back a reader who is already higher up", () => {
    const { c, auto } = pinnedAtTheEnd();
    c.scrollTop = 200;
    c.fireScroll();
    c.setScrollHeight(1100);
    c.scrollTop = 150;
    c.fireScroll();
    expect(auto.pinned).toBe(false);
    expect(c.scrollTop).toBe(150);
  });
});

describe("a message sent after a small move at the end (TD-5469)", () => {
  /** Two fingers rest on a trackpad: the chat stands *up* px above its end. */
  function nudged(up: number) {
    const c = fakeContainer({ scrollTop: 500 });
    const content = fakeObserver();
    const auto = createAutoScroll(c, content.observe);
    c.wheel(-1);
    c.scrollTop = 500 - up;
    c.fireScroll();
    expect(auto.pinned).toBe(false);
    return { c, content, auto };
  }

  it("follows the message and its reply again", () => {
    for (const up of [0, 4, BOTTOM_THRESHOLD_PX]) {
      const { c, content, auto } = nudged(up);
      auto.messageSent();
      expect(auto.pinned).toBe(true);
      c.setScrollHeight(1400);
      content.grow();
      expect(c.scrollTop).toBe(900);
    }
  });

  it("leaves a reader who is further up where they are", () => {
    const { c, content, auto } = nudged(BOTTOM_THRESHOLD_PX + 1);
    auto.messageSent();
    c.setScrollHeight(1400);
    content.grow();
    expect(auto.pinned).toBe(false);
    expect(c.scrollTop).toBe(500 - BOTTOM_THRESHOLD_PX - 1);
  });

  it("and one whom the reply has left behind since", () => {
    const { c, content, auto } = nudged(4);
    c.setScrollHeight(1400);
    content.grow();
    auto.messageSent();
    expect(auto.pinned).toBe(false);
  });

  it("stays near the end while the text wraps anew in a narrower window", () => {
    vi.useFakeTimers();
    try {
      vi.advanceTimersByTime(10_000);
      const { c, content, auto } = nudged(4);
      c.setClientWidth(500);
      content.grow();
      vi.advanceTimersByTime(850); // a frame, on a slow computer
      c.setScrollHeight(1400); // its rows, measured
      content.grow();
      expect(auto.pinned).toBe(false);
      expect(c.scrollTop).toBe(896);
      c.fireScroll();
      expect(c.scrollTop).toBe(896);
      auto.messageSent();
      expect(auto.pinned).toBe(true);

      // The reader's own move goes on being theirs.
      const moved = nudged(4);
      moved.c.setClientWidth(500);
      moved.c.setScrollHeight(1400);
      moved.content.grow();
      moved.c.wheel(-1);
      moved.c.scrollTop = 600;
      moved.c.fireScroll();
      expect(moved.c.scrollTop).toBe(600);

      // And what is written later leaves them behind, as ever.
      const later = nudged(4);
      later.c.setClientWidth(500);
      later.content.grow();
      vi.advanceTimersByTime(3000);
      later.c.setScrollHeight(1400);
      later.content.grow();
      later.auto.messageSent();
      expect(later.auto.pinned).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not count the room that a long message takes while it is typed", () => {
    const { c, content, auto } = nudged(4);
    c.setClientHeight(400);
    content.grow();
    auto.messageSent();
    expect(auto.pinned).toBe(true);
    expect(c.scrollTop).toBe(600);
  });
});

describe("a key at the end of the chat (TD-5469)", () => {
  it("takes hold of the end again, though nothing moves", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    c.wheel(-1);
    expect(auto.pinned).toBe(false);
    auto.leaveFor(500); // a click on the last turn in the Activity pane
    expect(auto.pinned).toBe(false);
    auto.keyTo(500); // End, or Page Down
    expect(auto.pinned).toBe(true);
  });

  it("does not when it goes up, though it ends near it", () => {
    const c = fakeContainer({ scrollTop: 500 });
    const auto = createAutoScroll(c);
    c.wheel(-1);
    auto.keyTo(470);
    expect(auto.pinned).toBe(false);
  });
});

describe("observeSize", () => {
  it("is absent where the platform has no ResizeObserver", () => {
    const saved = globalThis.ResizeObserver;
    // @ts-expect-error -- removing the global for the test
    delete globalThis.ResizeObserver;
    try {
      expect(observeSize({} as Element)).toBeUndefined();
    } finally {
      globalThis.ResizeObserver = saved;
    }
  });

  it("calls back on each resize and disconnects on undo", () => {
    const saved = globalThis.ResizeObserver;
    const seen: { observed: unknown[]; disconnected: boolean; fire: () => void } = {
      observed: [],
      disconnected: false,
      fire: () => {},
    };
    class FakeObserver {
      constructor(callback: () => void) {
        seen.fire = callback;
      }
      observe(target: unknown) {
        seen.observed.push(target);
      }
      disconnect() {
        seen.disconnected = true;
      }
      unobserve() {}
    }
    globalThis.ResizeObserver = FakeObserver as unknown as typeof ResizeObserver;
    try {
      const element = {} as Element;
      const observe = observeSize(element);
      expect(observe).toBeDefined();
      let grew = 0;
      const undo = observe!(() => {
        grew += 1;
      });
      expect(seen.observed).toEqual([element]);
      seen.fire();
      seen.fire();
      expect(grew).toBe(2);
      undo();
      expect(seen.disconnected).toBe(true);
      expect(observeSize(null)).toBeUndefined();
    } finally {
      globalThis.ResizeObserver = saved;
    }
  });
});
