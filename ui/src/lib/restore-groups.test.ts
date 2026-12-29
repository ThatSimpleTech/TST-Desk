// TD-5585: what the restore dialog says of each file, without a window.

import { describe, expect, it } from "vitest";
import fixtures from "./protocol-fixtures.json";
import type { FilesRestorePreview, RestoreFileEntry } from "./protocol";
import { byFolder, fileNote, gitLabel, notCovered, notDone, restoreGroups, someOf } from "./restore-groups";

const PROJECT = fixtures.files_restore_preview_project as FilesRestorePreview;
const BRANCH = fixtures.files_restore_preview as FilesRestorePreview;

const file = (path: string, more: Partial<RestoreFileEntry> = {}): RestoreFileEntry => ({
  path,
  change: "modify",
  hand_edited: false,
  ...more,
});
const nobody = () => null;

describe("whose change each file is", () => {
  it("puts what others changed too apart, and what can't come back last", () => {
    const groups = restoreGroups(PROJECT);
    expect(groups.map((g) => [g.title, g.ticks, g.files.map((f) => f.path)])).toEqual([
      ["Changed while this chat worked", false, ["src/app.py", "out/a.txt", "docs/intro.md"]],
      ["Another chat changed these", true, ["shared.txt"]],
      ["Changed by hand", true, ["notes.md"]],
      ["Not certain who changed these", true, [".env"]],
      ["These can't be put back", false, ["film.mp4"]],
    ]);
  });

  it("names only the agent's edits where only those are known", () => {
    expect(restoreGroups(BRANCH).map((g) => g.title)).toEqual(["Edited by the agent", "Changed by hand"]);
  });
});

describe("a file's line", () => {
  it("claims an edit for the agent only where a file tool made it", () => {
    expect(fileNote(file("a"), nobody)).toBe("Undo the agent's changes.");
    expect(fileNote(file("a", { by: "this" }), nobody)).toBe("Undo the agent's changes.");
    expect(fileNote(file("a", { by: "this", by_command: true }), nobody)).toBe("Undo the changes.");
    expect(fileNote(file("a", { by: "this", by_command: true, change: "delete" }), nobody)).toBe("Delete (a new file).");
    expect(fileNote(file("a", { by: "this", by_command: true, change: "recreate" }), nobody)).toBe(
      "Bring back (it was deleted).",
    );
    expect(fileNote(file("a", { by: "this", by_command: true, change: "delete", kind: "folder" }), nobody)).toBe(
      "Delete (a new folder).",
    );
  });

  it("says that others' words stay, who else, what still runs, and why no content shows", () => {
    expect(fileNote(file("a", { by: "this", keeps_others: true }), nobody)).toBe(
      "Undo the agent's changes. What others changed in it stays.",
    );
    const titles: Record<string, string> = { "sess-2": "Fix the tests" };
    const shared = file("a", { by: "other_chat", hand_edited: true, by_command: true, chats: ["sess-2", "gone"] });
    expect(fileNote(shared, (id) => titles[id] ?? null)).toBe("Undo the changes. By “Fix the tests”.");
    expect(fileNote(file("a", { by: "running", by_command: true }), nobody)).toContain("may change it again");
    expect(fileNote(file(".env", { by: "this", name_only: true }), nobody)).toContain("only its name is shown");
  });

  it("says why one can't come back, also for a word it doesn't know", () => {
    expect(fileNote(file("a", { lost: "room" }), nobody)).toBe(
      "Stays as it is: there was no room to keep it.",
    );
    expect(fileNote(file("a", { lost: "Input/output error" }), nobody)).toBe("Stays as it is: Input/output error.");
  });
});

describe("what the undo doesn't know", () => {
  it("has a line for each reason, with the first names", () => {
    expect(notCovered(PROJECT.not_covered ?? [])).toEqual([
      "Folders that a tool makes again stay as they are: node_modules.",
      "These can't be read, so nothing is known of them: secret.txt.",
    ]);
    expect(notCovered([{ path: ".", why: "slow" }])[0]).toContain("takes too long to look through");
    expect(notCovered([{ path: ".", why: "link" }])[0]).toContain("is a link now");
    expect(notCovered([{ path: "a", why: "odd" }])).toEqual(["Not known: a (odd)."]);
    expect(someOf(["a", "b", "c"], 2)).toBe("a, b and 1 more");
  });

  it("says what was asked for and stayed", () => {
    expect(notDone([{ path: "table.xlsx", why: "in_use" }])).toBe(
      "Could not put back: table.xlsx (another program has it open).",
    );
  });
});

describe("the tick for git's own state", () => {
  it("says which branch and how many commits go or come", () => {
    expect(gitLabel((PROJECT.git_state ?? [])[0])).toBe(
      "Also put back the project's git state (branch main, without 2 commits made since).",
    );
    expect(gitLabel({ folder: "lib/x", branch: "main", branch_now: "main", commits_back: 1 })).toBe(
      "Also put back the git state of lib/x (with 1 commit that went away).",
    );
    expect(gitLabel({ branch: "main", branch_now: "main", by: "hand" })).toBe(
      "Also put back the project's git state (what is staged, tags, stashes). Something else than this chat had a part in it.",
    );
  });
});

it("groups the files by the folder at the project's top, largest first", () => {
  const files = ["a.txt", "out/1", "out/sub/2", "src/x"].map((path) => file(path));
  files.push(file("empty", { kind: "folder" }));
  expect(byFolder(files).map((f) => [f.name, f.files.length])).toEqual([
    ["out", 2],
    ["", 1],
    ["src", 1],
    ["empty", 1],
  ]);
});
