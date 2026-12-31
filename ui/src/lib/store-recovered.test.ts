// ERR2B-04: when a store file could not be read, the computer's window says
// so once, as a banner, with what came back and where the file was kept.

import { describe, expect, it } from "vitest";
import { storeRecoveredNotice } from "./error-copy";

describe("store_recovered", () => {
  it("names what came back and where the damaged file is", () => {
    const notice = storeRecoveredNotice({
      store: "sessions",
      kept_as: "sessions.json.damaged-20261128T040000Z",
      from_backup: 3,
      rebuilt: 1,
    });
    expect(notice.severity).toBe("banner");
    expect(notice.title).toBe("Your chat list file could not be read");
    expect(notice.body).toContain("Recovered 3 from the last good copy and 1 rebuilt from their folders.");
    expect(notice.body).toContain("sessions.json.damaged-20261128T040000Z");
    expect(notice.body).toContain("will not be written over");
  });

  it("says when nothing could be recovered", () => {
    const notice = storeRecoveredNotice({ store: "jobs", kept_as: "jobs.json.damaged-x", from_backup: 0, rebuilt: 0 });
    expect(notice.title).toBe("Your scheduled jobs file could not be read");
    expect(notice.body.startsWith("Nothing could be recovered from it.")).toBe(true);
  });

  it("names no kept file when the chat list was gone (TD-5568)", () => {
    const notice = storeRecoveredNotice({ store: "sessions", kept_as: "", from_backup: 2, rebuilt: 1 });
    expect(notice.title).toBe("Your chat list file was missing");
    expect(notice.body).toBe("Recovered 2 from the last good copy and 1 rebuilt from their folders.");
  });

  it("names a damaged audit log and where it was kept (ERR2B-06)", () => {
    const n = storeRecoveredNotice({ store: "audit", kept_as: "audit.db.damaged-x", from_backup: 0, rebuilt: 0 });
    expect(n.title).toBe("The audit log was damaged");
    expect(n.body).toContain("audit.db.damaged-x");
  });

  it("says when this run's audit log is in memory only (ERR2B-06)", () => {
    const n = storeRecoveredNotice({ store: "audit", kept_as: "", from_backup: 0, rebuilt: 0, memory_only: true });
    expect(n.title).toBe("The audit log could not be opened");
    expect(n.body).toContain("in memory only");
  });

  it("names a small file that starts anew (TD-5569)", () => {
    const stars = storeRecoveredNotice({ store: "stars", kept_as: "session_stars.yaml.damaged-x", from_backup: 0, rebuilt: 0 });
    expect(stars.title).toBe("The list of starred chats could not be read");
    expect(stars.body).toContain("kept as session_stars.yaml.damaged-x in the data folder");
    const setting = storeRecoveredNotice({ store: "setting", kept_as: "coworker.yaml.damaged-x", from_backup: 0, rebuilt: 0 });
    expect(setting.title).toBe("coworker.yaml could not be read");
    const pins = storeRecoveredNotice({ store: "project_pins", kept_as: "/w/.tst/context/pins.yaml.damaged-x", from_backup: 0, rebuilt: 0 });
    expect(pins.body).toContain("kept as /w/.tst/context/pins.yaml.damaged-x and will not");
  });

  it("says what became of the paired devices and of a chat's memory (TD-5574)", () => {
    const row = { from_backup: 0, rebuilt: 0 };
    const phones = storeRecoveredNotice({ ...row, store: "phones", kept_as: "remote-devices.yaml.corrupt-1" });
    expect(phones.title).toBe("The list of paired phones could not be read");
    expect(phones.body).toContain("They have to be paired again. The unreadable file was kept as remote-devices.yaml.corrupt-1");
    const chat = storeRecoveredNotice({ ...row, store: "conversation", kept_as: "sessions/s/conversation.json.damaged-1" });
    expect(chat.title).toBe("What the agent knew of a chat could not be read");
    expect(chat.body).toContain("made again from the record of the chat");
    expect(chat.body).not.toContain("Nothing could be recovered");
  });
});
