// @vitest-environment jsdom
//
// TD-5567: a pause waits for the person, an error does not. The banner says
// which of the two it is, and which button goes on, so a look can mark them
// apart. The words and the buttons are the same in every look.

import { afterEach, beforeEach, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import NotificationBanner from "./NotificationBanner.svelte";
import { banners, dismiss, notify } from "./notifications.svelte.js";
import { session } from "./session-status.svelte.js";

let target: HTMLElement;
let app: ReturnType<typeof mount>;

beforeEach(() => {
  session.sessionId = "one";
  session.state = "paused";
  notify("paused:Session paused", { severity: "banner", title: "Session paused", body: "The spending limit is reached." });
  notify("failed", { severity: "banner", title: "Session failed", body: "The session ended." });
  target = document.createElement("div");
  document.body.appendChild(target);
  app = mount(NotificationBanner, { target });
  flushSync();
});

afterEach(() => {
  unmount(app);
  target.remove();
  for (const banner of [...banners]) dismiss(banner.id);
  session.sessionId = null;
  session.state = "none";
});

const banner = (title: string): HTMLElement =>
  [...target.querySelectorAll<HTMLElement>('[data-part~="banner"]')].find((el) => el.textContent?.includes(title))!;

it("marks the pause and not the failure", () => {
  expect(banner("Session paused").dataset.state).toBe("paused");
  expect(banner("Session failed").dataset.state).toBeUndefined();
});

it("names the button that goes on", () => {
  expect(banner("Session paused").querySelector('[data-part~="banner-resume"]')?.textContent).toBe("Resume");
});
