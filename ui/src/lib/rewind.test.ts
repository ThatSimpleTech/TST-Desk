// TD-5125: the "Restore files to here" dialog's state, without a socket.

import { describe, expect, it } from "vitest";
import fixtures from "./protocol-fixtures.json";
import type { DaemonEventUnion, FilesRestored, FilesRestorePreview } from "./protocol";
import {
  closeRewind,
  createRewindState,
  hasWork,
  isRewindError,
  openRewind,
  reduceRewind,
  restoreCount,
  restoredSummary,
  restoreLabel,
  restoreRequest,
  setTicked,
  toggleGit,
  toggleTicked,
} from "./rewind";

const PREVIEW = fixtures.files_restore_preview as FilesRestorePreview;
const EMPTY = fixtures.files_restore_preview_empty as FilesRestorePreview;
const RESTORED = fixtures.files_restored as FilesRestored;
const PROJECT = fixtures.files_restore_preview_project as FilesRestorePreview;
const UNDOABLE = fixtures.files_restored_undo as FilesRestored;

function opened(resend: string | null = null) {
  const state = createRewindState();
  const ask = openRewind(state, "sess-1", "turn-1", 2, resend);
  return { state, ask };
}

describe("rewind dialog state", () => {
  it("asks the daemon for the turn's preview and waits for it", () => {
    const { state, ask } = opened();
    expect(ask).toEqual({ type: "preview_restore_files", session_id: "sess-1", turn_id: "turn-1" });
    expect(state.phase).toBe("loading");
    reduceRewind(state, PREVIEW);
    expect(state.phase).toBe("ready");
    expect(state.preview?.plan_id).toBe(PREVIEW.plan_id);
  });

  it("ignores another turn's or another session's preview", () => {
    const { state } = opened();
    reduceRewind(state, { ...PREVIEW, turn_id: "turn-9" });
    reduceRewind(state, { ...PREVIEW, session_id: "sess-2" });
    expect(state.phase).toBe("loading");
  });

  it("restores without the hand-edited files unless they are ticked", () => {
    const { state } = opened();
    reduceRewind(state, PREVIEW);
    expect(restoreCount(state)).toBe(3);
    toggleTicked(state, "notes.md");
    expect(restoreCount(state)).toBe(4);
    toggleTicked(state, "notes.md");
    const request = restoreRequest(state);
    expect(request).toEqual({
      type: "restore_files",
      session_id: "sess-1",
      turn_id: "turn-1",
      plan_id: PREVIEW.plan_id,
      include_hand_edited: [],
    });
    expect(state.phase).toBe("restoring");
  });

  it("sends a ticked hand-edited file, and nothing that is not one", () => {
    const { state } = opened();
    reduceRewind(state, PREVIEW);
    toggleTicked(state, "notes.md");
    toggleTicked(state, "src/app.py"); // not hand-edited: never named
    expect(restoreRequest(state)?.include_hand_edited).toEqual(["notes.md"]);
  });

  it("has nothing to send when nothing changed since the turn", () => {
    const { state } = opened();
    reduceRewind(state, { ...EMPTY, turn_id: "turn-1" });
    expect(state.phase).toBe("ready");
    expect(restoreRequest(state)).toBeNull();
  });

  it("finishes on the turn's files_restored, and resends an edit then", () => {
    const plain = opened().state;
    reduceRewind(plain, PREVIEW);
    restoreRequest(plain);
    expect(reduceRewind(plain, RESTORED)).toBeNull();
    expect(plain.phase).toBe("done");

    const edit = opened("try again, smaller").state;
    reduceRewind(edit, PREVIEW);
    restoreRequest(edit);
    expect(reduceRewind(edit, RESTORED)).toBe("fork");
  });

  it("hands back an edit that never went out when it closes", () => {
    const refused = opened("try again, smaller").state;
    reduceRewind(refused, {
      type: "error",
      seq: 1,
      session_id: "sess-1",
      code: "rewind_grok",
      message: "Grok sessions keep no checkpoints.",
      in_reply_to: "preview_restore_files",
    });
    expect(refused.phase).toBe("error");
    expect(closeRewind(refused)).toEqual({ turnId: "turn-1", text: "try again, smaller" });
    expect(refused.phase).toBe("closed");
    expect(refused.resend).toBeNull();

    expect(closeRewind(opened().state)).toBeNull();
  });

  it("shows the daemon's refusal of its own request in the dialog", () => {
    const { state } = opened();
    const refusal: DaemonEventUnion = {
      type: "error",
      seq: 1,
      session_id: "sess-1",
      code: "turn_in_progress",
      message: "Files can be restored when the turn ends.",
      in_reply_to: "preview_restore_files",
    };
    expect(isRewindError(state, refusal)).toBe(true);
    reduceRewind(state, refusal);
    expect(state.phase).toBe("error");
    expect(state.error).toBe("Files can be restored when the turn ends.");
    const other = { ...refusal, in_reply_to: "fork_from" };
    expect(isRewindError(state, other)).toBe(false);
  });

  it("says what came back, and what was left alone", () => {
    expect(restoredSummary(RESTORED)).toBe(
      "Put back 2 files, removed 1 file. Left 1 file you changed by hand untouched.",
    );
  });
});

describe("a restore from the undo store (TD-5585)", () => {
  function ready() {
    const { state } = opened();
    reduceRewind(state, PROJECT);
    return state;
  }

  it("counts what goes back by itself, and never what can't", () => {
    const state = ready();
    expect(restoreCount(state)).toBe(3);
    setTicked(state, ["shared.txt", "notes.md", "film.mp4"], true);
    expect(restoreCount(state)).toBe(5);
    setTicked(state, ["shared.txt"], false);
    expect(restoreLabel(state)).toBe("Restore 4 files");
    expect(restoreRequest(state)?.include_hand_edited).toEqual(["notes.md"]);
  });

  it("puts git's own state back only when that is ticked", () => {
    const state = ready();
    expect(state.gitTicked).toEqual([]);
    toggleGit(state, "");
    expect(restoreRequest(state)).toMatchObject({ git_state: [""] });
    const plain = ready();
    expect(restoreRequest(plain)).not.toHaveProperty("git_state");
  });

  it("can put back git's state alone", () => {
    const { state } = opened();
    reduceRewind(state, { ...PROJECT, files: [] });
    expect(hasWork(state)).toBe(false);
    expect(restoreRequest(state)).toBeNull();
    toggleGit(state, "");
    expect(restoreLabel(state)).toBe("Restore the git state");
    expect(restoreRequest(state)).not.toBeNull();
  });

  it("takes a restore back, with the git state that it had put back", () => {
    const state = createRewindState();
    const ask = openRewind(state, "sess-1", "turn-1", null, null, { seq: 9, gitState: [""] });
    expect(ask).toEqual(fixtures.preview_restore_files_undo);
    reduceRewind(state, PROJECT); // the message's own preview: not what was asked
    expect(state.phase).toBe("loading");
    reduceRewind(state, { ...PROJECT, undoes: 9 });
    expect(state.gitTicked).toEqual([""]);
    expect(restoreRequest(state)).toMatchObject({ undoes: 9, git_state: [""] });
    reduceRewind(state, UNDOABLE);
    expect(state.phase).toBe("restoring");
    reduceRewind(state, { ...UNDOABLE, seq: 12, undoes: 9 });
    expect(state.phase).toBe("done");
  });

  it("says what others changed, what stayed, and that git went back", () => {
    expect(restoredSummary(UNDOABLE)).toBe(
      "Put back 2 files, removed 1 file, put back the git state. Left 3 files that others changed untouched. " +
        "Could not put back: table.xlsx (another program has it open).",
    );
  });
});
