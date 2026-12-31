// UPGRADE-02: config.yaml keys this version ignores are named once per
// window, so a typo there is never silent.

import { afterEach, describe, expect, it } from "vitest";
import type { DaemonEventUnion } from "./protocol";
import { banners, clearNotifications, notifyEvent, toasts } from "./notifications.svelte.js";
import { unknownConfigKeysNotice } from "./error-copy";

function setup(keys: string[]): DaemonEventUnion {
  return { type: "setup_state", seq: 1, config_unknown_keys: keys } as unknown as DaemonEventUnion;
}

afterEach(() => clearNotifications());

describe("unknown config keys", () => {
  it("are named once, however often setup_state comes", () => {
    notifyEvent(setup(["autonomy.verify_budget_usd"]));
    expect(toasts.some((t) => t.body.includes("autonomy.verify_budget_usd"))).toBe(true);
    clearNotifications();
    notifyEvent(setup(["autonomy.verify_budget_usd"]));
    expect(toasts).toHaveLength(0);
  });

  it("shortens a long list", () => {
    const body = unknownConfigKeysNotice(["a.b", "c.d", "e.f", "g.h", "i.j"]).body;
    expect(body).toContain("a.b, c.d, e.f and 2 more");
  });
});

describe("settings that were put back (TD-5542)", () => {
  const state = (config_put_back?: boolean) =>
    ({ type: "setup_state", seq: 1, config_put_back }) as unknown as DaemonEventUnion;

  it("are told once, and an engine that says nothing raises nothing", () => {
    notifyEvent(state());
    notifyEvent(state(false));
    expect(banners).toHaveLength(0);
    notifyEvent(state(true));
    expect(banners.map((b) => b.title)).toEqual(["config.yaml was missing"]);
    expect(banners[0].body).toContain("put the last copy that worked back");
    clearNotifications();
    notifyEvent(state(true));
    expect(banners).toHaveLength(0);
  });
});
