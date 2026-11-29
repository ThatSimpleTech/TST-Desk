// ERRORS-01: a request that fails inside the daemon, and a folder it cannot write.
import { describe, expect, it } from "vitest";

import { daemonErrorCopy } from "./error-copy";

describe("request failure copy", () => {
	it("names an internal error plainly instead of the raw code", () => {
		const copy = daemonErrorCopy("internal_error", "TST Desk hit an error handling that request.");
		expect(copy.title).toBe("That didn't work");
		expect(copy.title).not.toContain("internal_error");
		expect(copy.body).toContain("Copy diagnostics");
	});

	it("says a read-only folder can't be opened and what to do", () => {
		const copy = daemonErrorCopy(
			"workspace_not_writable",
			"TST Desk cannot write its settings folder (.tst) in /srv/ro: Permission denied.",
		);
		expect(copy.title).toBe("Can't open this folder");
		expect(copy.body).toContain("/srv/ro");
		expect(copy.body).toContain("Choose a folder you can write to");
	});
});
