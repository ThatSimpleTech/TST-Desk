// @vitest-environment jsdom
//
// What a job leaves, below its card (TD-5601): the result with Open, "4 files
// changed" with each file before and now, and "A first version is ready" while
// the app still checks it. Opened on the computer that has the file, on a
// phone, in a browser and in the window of another computer.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const wire = vi.hoisted(() => ({
  events: new Set<(event: unknown) => void>(),
  states: new Set<(state: string) => void>(),
  sent: [] as Record<string, unknown>[],
  up: true,
  opened: [] as string[],
}));

vi.mock("./connection-status.svelte.js", async (real) => ({
  ...(await real<typeof import("./connection-status.svelte.js")>()),
  onDaemonEvent: (handler: (event: unknown) => void) => {
    wire.events.add(handler);
    return () => wire.events.delete(handler);
  },
  onConnectionState: (handler: (state: string) => void) => {
    wire.states.add(handler);
    return () => wire.states.delete(handler);
  },
  sendToDaemon: (msg: Record<string, unknown>) => wire.up && wire.sent.push(msg) > 0,
}));
vi.mock("./open-file", async (real) => ({
  ...(await real<typeof import("./open-file")>()),
  openSessionPath: async (_: string, path: string) => wire.opened.push(path) > 0,
}));

import { createChatState, createChatStore, type ChatDeps, type ChatState } from "./chat-store";
import { chat as shown } from "./chat-store.svelte.js";
import MessageBubble from "./components/chat/MessageBubble.svelte";
import TurnChangesDialog from "./components/TurnChangesDialog.svelte";
import { ws } from "./connection-status.svelte.js";
import { configureDownloads, resetDownloads } from "./downloads.svelte.js";
import type { FileHost, FileSink } from "./file-sink";
import { claimedInline } from "./inline-errors";
import { changeGroups, changeNote, resultName, resultRow } from "./job-result";
import { closeChanges, openings, startJobResults } from "./job-result-store.svelte.js";
import type { ChangedFile, DaemonEventUnion, ResultFile, TurnComplete } from "./protocol";
import fixtures from "./protocol-fixtures.json";
import type { Platform, SentFileRef } from "./sent-files";

const COPY = fixtures.result_file_copy.file;

let seq = 1;
let target: HTMLElement;
let mounted: ReturnType<typeof mount>[] = [];
let stop: () => void = () => {};
let fetched: SentFileRef[] = [];
let ran: string[] = [];

function ev(event: Record<string, unknown>): DaemonEventUnion {
  seq += 1;
  return { session_id: "s1", seq, ...event } as DaemonEventUnion;
}

function emit(event: Record<string, unknown>): DaemonEventUnion {
  const said = ev(event);
  for (const handler of [...wire.events]) handler(said);
  flushSync();
  return said;
}

/** A device that has every file at once. */
function on(platform: Platform): void {
  const sink = (ref: SentFileRef): FileSink => ({
    begin: async () => {
      fetched.push(ref);
      return { have: ref.size, state: "verified" };
    },
    append: async (offset) => offset,
    finish: async () => ({ ok: true }),
    status: async () => ({ state: "none", have: 0 }),
    discard: async () => {},
  });
  const does = (what: string) => async () => void ran.push(what);
  const host: FileHost = {
    platform,
    sink,
    open: does("open"),
    reveal: does("reveal"),
    saveAs: async () => null,
    saveToDownloads: async () => "",
    remove: does("remove"),
    keepAwake: () => {},
  };
  configureDownloads({ platform, host, send: () => true, machine: () => "studio-mac" });
}

function chat(): { state: ChatState; apply: (...events: DaemonEventUnion[]) => void } {
  const deps: ChatDeps = { send: () => true, attach: () => {}, detach: () => {} };
  const state = createChatState();
  const store = createChatStore(deps, state);
  const row = { state: "idle", created_at: "2026-12-24T10:00:00Z", updated_at: "2026-12-24T10:00:00Z" };
  const flags = { event_count: 0, archived: false, starred: false };
  const sessions = [{ session_id: "s1", workspace_path: "/w", ...row, ...flags }];
  store.applyEvent({ type: "session_list", seq: 1, sessions } as unknown as DaemonEventUnion);
  store.applyEvent(ev({ type: "user_turn", turn_id: "t1", content: "make the cards" }));
  store.applyEvent(ev({ type: "assistant_delta", delta: "All done." }));
  return { state, apply: (...events) => events.forEach((event) => store.applyEvent(event)) };
}

function show(state: ChatState, turnLive = false): HTMLElement {
  for (const one of mounted) void unmount(one);
  shown.sessionId = state.sessionId;
  shown.messages = state.messages;
  shown.firstVersion = state.firstVersion;
  const message = state.messages.findLast((one) => one.role === "assistant")!;
  mounted = [mount(MessageBubble, { target, props: { message, turnLive } }), mount(TurnChangesDialog, { target })];
  flushSync();
  return target;
}

function ended(how: Partial<TurnComplete> = {}): DaemonEventUnion {
  const turn = { tokens: 1, cost: 0, tier: "brain", duration: 1, failed: false, error_code: null };
  return ev({ type: "turn_complete", ...turn, card: { state: "done", line: null, more: 0 }, ...how });
}

function left(result: string[], count = 0, files: ChangedFile[] = []): Partial<TurnComplete> {
  return { result, changed: files, changed_count: count, turn_id: "t1" };
}

function end(how: Partial<TurnComplete>, sessionId = "s1"): HTMLElement {
  const { state, apply } = chat();
  apply(ended(how));
  state.sessionId = sessionId;
  return show(state);
}

function words(element: Element | null | undefined): string {
  return (element?.textContent ?? "").replace(/\s+/g, " ").trim();
}

const box = () => target.querySelector<HTMLElement>('[data-part~="turn-ending"]');
const note = () => words(target.querySelector('[data-part~="result-file-note"]'));
const button = (label: string) => [...target.querySelectorAll("button")].find((one) => words(one) === label);

function press(label: string): void {
  expect(button(label), label).toBeDefined();
  button(label)!.click();
  flushSync();
}

async function settle(): Promise<void> {
  for (let i = 0; i < 40; i += 1) await Promise.resolve();
  flushSync();
}

beforeEach(() => {
  Object.assign(wire, { sent: [], up: true, opened: [] });
  fetched = [];
  ran = [];
  for (const key of Object.keys(openings)) delete openings[key];
  resetDownloads();
  on("desktop");
  ws.state = "connected";
  target = document.createElement("div");
  document.body.appendChild(target);
  stop = startJobResults();
});

afterEach(() => {
  closeChanges();
  stop();
  for (const one of mounted) void unmount(one);
  mounted = [];
  target.remove();
  resetDownloads();
});

describe("the box at the end", () => {
  it("is the title, the file with Open, and how many files changed", () => {
    end(left(["out/cards.pdf", "cards.html"], 4));
    expect(box()?.dataset.has).toBe("result");
    expect(words(box())).toBe("Done cards.pdf Open 4 files changed");
  });

  it.each([
    ["a job that made nothing", {}, "Done"],
    ["an older engine", { result: undefined, changed_count: undefined }, "Done"],
    ["a file, and nobody can tell what changed", { result: ["cards.pdf"], changed_count: null }, "Done cards.pdf Open"],
    ["one change and no file to open", left([], 1), "Done 1 file changed"],
  ])("of %s", (_, how, said) => {
    end(how as Partial<TurnComplete>);
    expect(words(box())).toBe(said);
  });

  it("keeps the sentence of a card that has one", () => {
    end({ ...left(["cards.pdf"], 2), card: { state: "not_finished", line: "A test still fails.", more: 0 } });
    expect(words(box())).toBe("Not finished A test still fails. cards.pdf Open 2 files changed");
  });

  it("is not there on a turn that failed or was stopped", () => {
    end({ ...left(["cards.pdf"], 2), card: null, error_code: "stopped" });
    expect(box()).toBeNull();
    expect(target.textContent).not.toContain("cards.pdf");
  });
});

describe("a name", () => {
  it("shows what hides or turns text, on one line", () => {
    expect(resultName("out/a\u202efdp.exe")).toBe("a⟨RLO U+202E⟩fdp.exe");
    expect(resultName("two\nlines.md")).toBe("two lines.md");
  });

  it("keeps the end of a long one in sight", () => {
    end(left([`${"a long name ".repeat(12)}final.pdf`]));
    expect(words(target.querySelector(".result .tail"))).toBe("final.pdf");
  });
});

describe("Open on the computer that has the file", () => {
  it("asks the engine, then opens the file", async () => {
    end(left(["out/cards.pdf"]));
    press("Open");
    expect(wire.sent).toEqual([{ type: "open_result", session_id: "s1", path: "out/cards.pdf" }]);
    expect(button("Open")?.disabled).toBe(true);
    emit({ type: "result_file", path: "out/cards.pdf", full_path: "/w/out/cards.pdf", file: null, whole: true });
    await settle();
    expect(wire.opened).toEqual(["/w/out/cards.pdf"]);
    expect(button("Open")?.disabled).toBe(false);
  });

  it("says that the file is gone, once and beside its name", () => {
    end(left(["cards.pdf"]));
    press("Open");
    const why = "cards.pdf is not there any more.";
    const refusal = { type: "error", code: "file_missing", message: why, in_reply_to: "open_result", files: ["cards.pdf"] };
    expect(claimedInline(emit(refusal))).toBe(true);
    expect(note()).toBe(why);
    expect(button("Open")?.disabled).toBe(false);
  });

  it("shows the folder of a program", async () => {
    end(left(["dist/Setup.exe"]));
    press("Show in folder");
    emit({ type: "result_file", path: "dist/Setup.exe", full_path: "/w/dist/Setup.exe", file: null, whole: true });
    await settle();
    expect(wire.opened).toEqual(["/w/dist"]);
  });

  it("says so when the connection is gone, before or after the press", () => {
    end(left(["cards.pdf"]));
    press("Open");
    for (const handler of wire.states) handler("reconnecting");
    flushSync();
    expect(note()).toContain("Not connected");
    wire.up = false;
    press("Open");
    expect(note()).toContain("Not connected");
    expect(button("Open")?.disabled).toBe(false);
  });
});

describe("Open anywhere else", () => {
  const answer = (over: Partial<ResultFile> = {}) => ({ ...fixtures.result_file_copy, whole: true, ...over });

  it("fetches a copy and opens it on the phone", async () => {
    on("android");
    end(left(["site/index.html"]));
    press("Open");
    expect(wire.sent).toEqual([{ type: "open_result", session_id: "s1", path: "site/index.html", send: true }]);
    emit(answer({ session_id: "s1" }));
    await settle();
    expect(fetched.map((ref) => ref.artifactId)).toEqual([COPY.artifact_id]);
    expect(ran).toEqual(["open"]);
    expect(wire.opened).toEqual([]);
    expect(button("Open")).toBeDefined();
    expect(note()).toBe("");
  });

  it("says when a page's pictures stayed on the computer", async () => {
    on("android");
    end(left(["site/index.html"]));
    press("Open");
    emit(answer({ session_id: "s1", whole: false }));
    await settle();
    expect(note()).toBe("On the computer it opens with its pictures and styles.");
  });

  it("does the same in the window of another computer", async () => {
    end(left(["site/index.html"]), "s1:mch_0123456789ab");
    press("Open");
    expect(wire.sent[0]).toMatchObject({ type: "open_result", session_id: "s1:mch_0123456789ab", send: true });
  });

  it("offers no program on a phone, and says where it opens", () => {
    on("android");
    end(left(["dist/Setup.exe"], 3));
    expect(words(box())).toBe("Done Setup.exe This is a program for the computer. Open it there. 3 files changed");
  });

  it("offers nothing that an old phone app can't do", () => {
    on("android-old");
    end(left(["cards.pdf"]));
    expect(words(box())).toBe("Done cards.pdf Update TST Desk on this phone to download files.");
  });

  it("downloads in a browser", () => {
    on("browser");
    end(left(["cards.pdf"]));
    expect(button("Download")).toBeDefined();
  });

  it("shows how far a big one is, and stops it", () => {
    const file = { artifactId: "a", sessionId: "s", name: "film.mp4", mime: "video/mp4", size: 2_000_000 } as SentFileRef;
    const view = { phase: "downloading" as const, have: 1_000_000, rate: 0, note: null, waiting: false, waitingFor: null, savedTo: null };
    const row = resultRow("film.mp4", { platform: "android", here: false }, { file, view });
    expect(row.button).toEqual({ label: "Cancel", press: "cancel" });
    expect(row.note).toContain("of");
  });
});

describe("how many files changed", () => {
  const files = fixtures.turn_changes.files as ChangedFile[];

  it("opens each of them, before and now", () => {
    end(left(["cards.html"], 3, files.slice(0, 2)));
    press("3 files changed");
    expect(wire.sent).toEqual([{ type: "show_turn_changes", session_id: "s1", turn_id: "t1" }]);
    const dialog = () => words(target.querySelector('[data-part~="changes"]'));
    expect(dialog()).toContain("cards.html New.");
    expect(dialog()).toContain("Looking at what changed");
    emit({ ...fixtures.turn_changes, session_id: "s1", turn_id: "t1" });
    expect(dialog()).not.toContain("Looking at");
    expect(dialog()).toContain("out/cards.pdf New. It is not text, so it can't be shown here.");
    expect(dialog()).toContain("Changed by hand .env Changed. It may hold keys, so only its name is shown.");
    expect(dialog()).toContain("+<h1>Pancakes</h1>");
    press("Close");
    expect(target.querySelector('[data-part~="changes"]')).toBeNull();
  });

  it("keeps the names when the copies are gone", () => {
    end(left([], 2, files.slice(0, 2)));
    press("2 files changed");
    const message = "TST Desk no longer has a copy of how these files were before.";
    const refusal = { type: "error", code: "restore_gone", message, in_reply_to: "show_turn_changes" };
    expect(claimedInline(emit(refusal))).toBe(true);
    const dialog = words(target.querySelector('[data-part~="changes"]'));
    expect(dialog).toContain(message);
    expect(dialog).toContain("notes.md");
  });

  it("names apart what somebody else changed", () => {
    expect(changeGroups(files).map((group) => [group.title, group.files.length])).toEqual([
      [null, 3],
      ["Changed by hand", 1],
    ]);
    expect(changeNote(files[1])).toBe("Changed. Somebody else changed it too.");
  });
});

describe("a first version", () => {
  const ready = () => ev({ type: "todo_loop", kind: "review_started", round: 1, result: ["site/index.html"] });

  it("is there to open while it is being checked", () => {
    const { state, apply } = chat();
    apply(ready(), ev({ type: "tool_call", tool_call_id: "c1", name: "shell", arguments: {} }));
    show(state, true);
    const row = target.querySelector<HTMLElement>('[data-part~="first-version"]');
    expect(words(row)).toBe(
      "A first version is ready It is still being checked. index.html Open Good enough, stop here",
    );
    press("Good enough, stop here");
    expect(wire.sent).toEqual([{ type: "stop_turn", session_id: "s1", good_enough: true }]);
    expect(button("Good enough, stop here")?.disabled).toBe(true);
  });

  it("stays in sight when a message joins the turn", () => {
    const { state, apply } = chat();
    apply(ready());
    const row = state.messages.at(-1)!;
    row.complete = true;
    show(state, true);
    expect(button("Good enough, stop here")).toBeDefined();
  });

  it("goes with the other notes once the job has ended", () => {
    const { state, apply } = chat();
    apply(ready(), ended(left(["site/index.html"], 1)));
    show(state);
    expect(target.querySelector('[data-part~="first-version"]')).toBeNull();
    expect(state.firstVersion).toBeNull();
    press("Notes on the work · 1");
    expect(words(target.querySelector('[data-part~="todo-note"]'))).toBe("A first version was ready: index.html");
    expect(words(box())).toBe("Done index.html Open 1 file changed");
  });

  it("is no row of its own from an engine that names no file", () => {
    const { state, apply } = chat();
    apply(ev({ type: "todo_loop", kind: "review_started", round: 1 }));
    show(state, true);
    expect(target.querySelector('[data-part~="first-version"]')).toBeNull();
  });
});
