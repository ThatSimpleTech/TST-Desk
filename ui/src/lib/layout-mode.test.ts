import { readdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { isNarrowViewport, NARROW_VIEWPORT_PX, narrowMediaQuery, shellChrome } from "./layout-mode";

const SHELL = readFileSync(
  resolve(dirname(fileURLToPath(import.meta.url)), "components/AppShell.svelte"),
  "utf-8",
);

const COMPONENTS = resolve(dirname(fileURLToPath(import.meta.url)), "components");

describe("narrow viewport (TD-3701)", () => {
  it("every phone style asks the same question as the code (TD-5528)", () => {
    const files = (dir: string): string[] =>
      readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
        const path = resolve(dir, entry.name);
        if (entry.isDirectory()) return files(path);
        return entry.name.endsWith(".svelte") ? [path] : [];
      });
    const styles = files(COMPONENTS);
    expect(styles.length).toBeGreaterThan(100);
    expect(
      styles.filter((path) => /@media \(max-width: 639px\) \{/.test(readFileSync(path, "utf-8"))),
    ).toEqual([]);
  });

  it("treats width below 640 as one-pane", () => {
    expect(NARROW_VIEWPORT_PX).toBe(640);
    expect(isNarrowViewport(639)).toBe(true);
    expect(isNarrowViewport(640)).toBe(false);
    // TD-5528: a phone on its side is one pane too. The keyboard does not
    // change the screen's height, so a tablet that is typing stays wide.
    expect(narrowMediaQuery()).toBe(
      "(max-width: 639px), (pointer: coarse) and (max-device-height: 499px)",
    );
  });

  it("hides rail and inspector by default when narrow; both stay optional", () => {
    expect(shellChrome(375)).toEqual({ rail: false, inspector: false });
    expect(shellChrome(375, { showRail: true })).toEqual({ rail: true, inspector: false });
    expect(shellChrome(375, { showInspector: true })).toEqual({ rail: false, inspector: true });
    expect(shellChrome(1024, { showRail: false, showInspector: false })).toEqual({
      rail: true,
      inspector: true,
    });
    expect(shellChrome(1024, { inspectorCollapsed: true })).toEqual({
      rail: true,
      inspector: false,
    });
  });

  it("AppShell CSS uses the same breakpoint the helper names", () => {
    expect(SHELL).toContain(`@media ${narrowMediaQuery()}`);
    expect(SHELL).toContain("shell-show-rail");
    expect(SHELL).toContain("shell-show-inspector");
    const mediaAt = SHELL.indexOf(`@media ${narrowMediaQuery()}`);
    const hideAt = SHELL.indexOf("shell-hide-inspector");
    expect(hideAt).toBeGreaterThan(-1);
    expect(hideAt).toBeLessThan(mediaAt);
  });
});
