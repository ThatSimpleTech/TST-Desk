// @vitest-environment jsdom
//
// TD-5125: "Restore files to here", mounted for real. A user row offers it;
// the dialog shows the files and the diff before anything is sent; a file
// changed by hand stays unticked; Edit and resend can take the same path and
// forks only once the files are back. The phone shows these same components.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const connection = vi.hoisted(() => {
  const handlers = new Set<(event: unknown) => void>();
  return { handlers, sent: [] as Record<string, unknown>[], up: true };
});
const chatStore = vi.hoisted(() => ({
  chat: { sessionId: "sess-1" as string | null },
  forks: [] as [number, string][],
  forkOk: true,
}));

vi.mock("./connection-status.svelte.js", () => ({
  onDaemonEvent: (handler: (event: unknown) => void) => {
    connection.handlers.add(handler);
    return () => connection.handlers.delete(handler);
  },
  sendToDaemon: (msg: Record<string, unknown>) => {
    if (!connection.up) return false;
    connection.sent.push(msg);
    return true;
  },
}));

vi.mock("./chat-store.svelte.js", () => ({
  chat: chatStore.chat,
  forkFrom: (userIndex: number, text: string) => {
    if (!chatStore.forkOk) return false;
    chatStore.forks.push([userIndex, text]);
    return true;
  },
  requestCompact: () => true,
  setBranch: () => true,
}));

import MessageBubble from "./components/chat/MessageBubble.svelte";
import RestoreFilesDialog from "./components/RestoreFilesDialog.svelte";
import fixtures from "./protocol-fixtures.json";
import type { ChatMessage } from "./chat-store";
import type { FilesRestored, FilesRestorePreview } from "./protocol";
import { closeRestore, startRewind } from "./rewind-store.svelte.js";
import { sessions } from "./sessions.svelte.js";

const PREVIEW = fixtures.files_restore_preview as FilesRestorePreview;
const RESTORED = fixtures.files_restored as FilesRestored;
const PROJECT = fixtures.files_restore_preview_project as FilesRestorePreview;
const UNDOABLE = fixtures.files_restored_undo as FilesRestored;

const ROW: ChatMessage = {
  id: "m1",
  role: "user",
  text: "make the button blue",
  complete: true,
  at: 0,
  userIndex: 0,
  siblingIndex: 0,
  siblingCount: 1,
  turnId: "turn-1",
};

let target: HTMLElement;
let mounted: ReturnType<typeof mount>[] = [];
let stop: () => void = () => {};

function emit(event: unknown): void {
  for (const handler of connection.handlers) handler(event);
  flushSync();
}

function button(label: string): HTMLButtonElement {
  const found = [...target.querySelectorAll("button")].find((b) => {
    const aria = (b.getAttribute("aria-label") ?? "").trim();
    const text = (b.textContent ?? "").replace(/\s+/g, " ").trim();
    return aria.startsWith(label) || text.startsWith(label);
  });
  expect(found, label).toBeDefined();
  return found!;
}

function click(label: string): void {
  button(label).click();
  flushSync();
}

function sentOf(type: string): Record<string, unknown>[] {
  return connection.sent.filter((m) => m.type === type);
}

beforeEach(() => {
  connection.sent.length = 0;
  connection.up = true;
  chatStore.forks.length = 0;
  chatStore.forkOk = true;
  target = document.createElement("div");
  document.body.appendChild(target);
  stop = startRewind();
  mounted = [
    mount(MessageBubble, { target, props: { message: ROW } }),
    mount(RestoreFilesDialog, { target }),
  ];
  flushSync();
});

afterEach(() => {
  closeRestore();
  for (const m of mounted) unmount(m);
  mounted = [];
  stop();
  target.remove();
});

describe("Restore files to here", () => {
  it("shows the files and the diff before anything is restored", () => {
    click("Restore files to here");
    expect(sentOf("preview_restore_files")).toEqual([
      { type: "preview_restore_files", session_id: "sess-1", turn_id: "turn-1" },
    ]);
    expect(target.textContent).toContain("Looking at what changed since");

    emit(PREVIEW);
    const text = target.textContent ?? "";
    expect(text).toContain("src/app.py");
    expect(text).toContain("Delete (the agent made it)");
    expect(text).toContain("Bring back (the agent deleted it)");
    expect(text).toContain("Changes to undo");
    expect(text).toContain("+new");
    expect(sentOf("restore_files")).toEqual([]);
  });

  it("leaves a hand-edited file alone unless it is ticked", () => {
    click("Restore files to here");
    emit(PREVIEW);
    const box = target.querySelector<HTMLInputElement>(".file--hand input[type=checkbox]");
    expect(box?.checked).toBe(false);
    expect(target.textContent).toContain("Changed by hand");

    click("Restore 3 files");
    expect(sentOf("restore_files")).toEqual([
      {
        type: "restore_files",
        session_id: "sess-1",
        turn_id: "turn-1",
        plan_id: PREVIEW.plan_id,
        include_hand_edited: [],
      },
    ]);
    emit(RESTORED);
    expect(target.textContent).toContain("Put back 2 files");
  });

  it("restores a hand-edited file the person ticks", () => {
    click("Restore files to here");
    emit(PREVIEW);
    const box = target.querySelector<HTMLInputElement>(".file--hand input[type=checkbox]")!;
    box.click();
    flushSync();
    click("Restore 4 files");
    expect(sentOf("restore_files")[0]?.include_hand_edited).toEqual(["notes.md"]);
  });

  it("Edit and resend offers the restore and forks after it", () => {
    click("Edit");
    const area = target.querySelector<HTMLTextAreaElement>("textarea.edit")!;
    area.value = "make the button green";
    area.dispatchEvent(new Event("input", { bubbles: true }));
    const box = target.querySelector<HTMLInputElement>(".restore-too input")!;
    box.click();
    flushSync();
    click("Save");

    expect(sentOf("preview_restore_files")).toHaveLength(1);
    expect(chatStore.forks).toEqual([]);
    emit(PREVIEW);
    click("Restore 3 files and resend");
    expect(chatStore.forks).toEqual([]);
    emit(RESTORED);
    expect(chatStore.forks).toEqual([[0, "make the button green"]]);
    expect(target.textContent).toContain("Your edited message was resent");
  });

  it("Edit and resend can skip the restore", () => {
    click("Edit");
    const area = target.querySelector<HTMLTextAreaElement>("textarea.edit")!;
    area.value = "make the button green";
    area.dispatchEvent(new Event("input", { bubbles: true }));
    target.querySelector<HTMLInputElement>(".restore-too input")!.click();
    flushSync();
    click("Save");
    emit(PREVIEW);
    click("Resend without restoring");
    expect(chatStore.forks).toEqual([[0, "make the button green"]]);
    expect(sentOf("restore_files")).toEqual([]);
  });

  describe("Edit and resend keeps the edited text when nothing is resent", () => {
    const REFUSAL = {
      type: "error",
      seq: 1,
      session_id: "sess-1",
      code: "rewind_grok",
      message: "Grok sessions keep no checkpoints, so there are no files to restore.",
      in_reply_to: "preview_restore_files",
    };

    function editWithRestore(text: string): void {
      click("Edit");
      const area = target.querySelector<HTMLTextAreaElement>("textarea.edit")!;
      area.value = text;
      area.dispatchEvent(new Event("input", { bubbles: true }));
      target.querySelector<HTMLInputElement>(".restore-too input")!.click();
      flushSync();
      click("Save");
      expect(target.querySelector("textarea.edit")).toBeNull();
    }

    function editBox(): { text: string | undefined; ticked: boolean | undefined } {
      return {
        text: target.querySelector<HTMLTextAreaElement>("textarea.edit")?.value,
        ticked: target.querySelector<HTMLInputElement>(".restore-too input")?.checked,
      };
    }

    it("gives the text back to the edit box when the restore is refused", () => {
      editWithRestore("make the button green");
      emit(REFUSAL);
      expect(target.textContent).toContain("Grok sessions keep no checkpoints");
      expect(target.textContent).toContain("Your edited message is kept");

      click("Close");
      expect(target.querySelector('[role="dialog"]')).toBeNull();
      expect(editBox()).toEqual({ text: "make the button green", ticked: true });
      expect(chatStore.forks).toEqual([]);
    });

    it("can resend the edit from the refusal without restoring", () => {
      editWithRestore("make the button green");
      emit(REFUSAL);
      click("Resend without restoring");
      expect(chatStore.forks).toEqual([[0, "make the button green"]]);
      expect(sentOf("restore_files")).toEqual([]);
      expect(target.querySelector('[role="dialog"]')).toBeNull();
      expect(target.querySelector("textarea.edit")).toBeNull();
    });

    it("gives the text back when the dialog is cancelled", () => {
      editWithRestore("make the button green");
      click("Cancel");
      expect(editBox()).toEqual({ text: "make the button green", ticked: true });

      // Saving again takes the same path, with the text as it was edited.
      click("Save");
      expect(sentOf("preview_restore_files")).toHaveLength(2);
      emit(PREVIEW);
      click("Cancel");
      expect(editBox().text).toBe("make the button green");
    });

    it("gives the text back when the fork after a restore doesn't go out", () => {
      chatStore.forkOk = false;
      editWithRestore("make the button green");
      emit(PREVIEW);
      click("Restore 3 files and resend");
      emit(RESTORED);
      expect(target.textContent).toContain("Your edited message wasn't sent");
      click("Done");
      expect(editBox()).toEqual({ text: "make the button green", ticked: true });
    });

    it("leaves the edit box closed after a restore that resent", () => {
      editWithRestore("make the button green");
      emit(PREVIEW);
      click("Restore 3 files and resend");
      emit(RESTORED);
      click("Done");
      expect(chatStore.forks).toEqual([[0, "make the button green"]]);
      expect(target.querySelector("textarea.edit")).toBeNull();
    });
  });

  it("shows a refusal in the dialog", () => {
    click("Restore files to here");
    emit({
      type: "error",
      seq: 1,
      session_id: "sess-1",
      code: "rewind_unavailable",
      message: "This workspace is not a git repository, so there are no checkpoints to restore.",
      in_reply_to: "preview_restore_files",
    });
    expect(target.textContent).toContain("not a git repository");
  });
});

describe("what changed is known whoever did it (TD-5585)", () => {
  function text(): string {
    return (target.textContent ?? "").replace(/\s+/g, " ");
  }

  function boxOf(path: string): HTMLInputElement | null {
    const row = [...target.querySelectorAll("li, label")].find((r) => r.textContent?.includes(path));
    return row?.querySelector<HTMLInputElement>("input[type=checkbox]") ?? null;
  }

  it("shows whose change each file is, with no tick set", () => {
    sessions.rows = [{ sessionId: "sess-2", title: "Fix the tests" } as (typeof sessions.rows)[number]];
    click("Restore files to here");
    expect(text()).not.toContain("Anything a command changed");
    emit(PROJECT);
    expect(text()).toContain("Changed while this chat worked");
    expect(text()).toContain("By “Fix the tests”.");
    expect(text()).toContain("Folders that a tool makes again stay as they are: node_modules.");
    expect(text()).toContain("Other folders and anything online stay as they are.");
    expect(text()).not.toContain("only the agent's own file edits are known");
    expect([...target.querySelectorAll<HTMLInputElement>("input[type=checkbox]")].map((b) => b.checked)).toEqual([
      false,
      false,
      false,
      false,
    ]);
    expect(boxOf("src/app.py")).toBeNull();
    expect(boxOf("film.mp4")).toBeNull();

    boxOf("shared.txt")!.click();
    boxOf("Also put back the project's git state")!.click();
    flushSync();
    click("Restore 4 files");
    expect(sentOf("restore_files")[0]).toMatchObject({ include_hand_edited: ["shared.txt"], git_state: [""] });
  });

  it("says when only the agent's own file edits are known", () => {
    click("Restore files to here");
    emit(PREVIEW);
    expect(text()).toContain("only the agent's own file edits are known");
    expect(text()).toContain("Anything a command changed stays as it is");
  });

  it("takes a finished restore back, from the dialog", () => {
    click("Restore files to here");
    emit(PROJECT);
    click("Restore 3 files");
    emit(UNDOABLE);
    click("Undo");
    expect(sentOf("preview_restore_files").at(-1)).toMatchObject({ turn_id: "turn-1", undoes: 9 });
    expect(target.querySelector('[role="dialog"]')?.getAttribute("aria-label")).toBe("Undo this restore");
    emit({ ...PROJECT, undoes: 9 });
    expect(boxOf("Also put back the project's git state")?.checked).toBe(true);
    click("Restore 3 files");
    expect(sentOf("restore_files").at(-1)).toMatchObject({ undoes: 9, git_state: [""] });
  });

  it("has no Undo for a restore that the engine can't take back", () => {
    click("Restore files to here");
    emit(PREVIEW);
    click("Restore 3 files");
    emit(RESTORED);
    const labels = [...target.querySelectorAll('[role="dialog"] button')].map((b) => b.textContent?.trim());
    expect(labels).toEqual(["Done"]);
  });

  it("shows folders where there are many files, a tick for all of one", () => {
    const made = Array.from({ length: 450 }, (_, i) => ({
      path: `out/${i}.txt`,
      change: "delete" as const,
      hand_edited: true,
      by: "other_chat" as const,
    }));
    click("Restore files to here");
    emit({ ...PROJECT, files: [...PROJECT.files, ...made], git_state: [] });
    expect(text()).toContain("out/ 450 files");
    expect(text()).not.toContain("out/7.txt");
    const all = target.querySelector<HTMLInputElement>('input[aria-label="All of out"]')!;
    all.click();
    flushSync();
    button("Restore 453 files");
    click("out/ 450 files");
    expect(text()).toContain("out/7.txt");
    expect(text()).not.toContain("out/449.txt");
    click("Show more");
    click("Show more");
    expect(text()).toContain("out/449.txt");
  });
});

describe("a user row with no number (TD-5201)", () => {
  it("offers Restore files to here, and nothing that names its turn by a number", () => {
    // An older chat whose history could not be lined up numbers no row.
    for (const m of mounted) unmount(m);
    target.replaceChildren();
    mounted = [
      mount(MessageBubble, { target, props: { message: { ...ROW, userIndex: undefined } } }),
      mount(RestoreFilesDialog, { target }),
    ];
    flushSync();
    const labels = [...target.querySelectorAll("button")].map(
      (b) => (b.getAttribute("aria-label") ?? b.textContent ?? "").trim(),
    );
    expect(labels).toContain("Restore files to here");
    expect(labels).not.toContain("Edit message");
    expect(labels).not.toContain("Summarize from here");
    click("Restore files to here");
    expect(sentOf("preview_restore_files")).toEqual([
      { type: "preview_restore_files", session_id: "sess-1", turn_id: "turn-1" },
    ]);
  });
});
