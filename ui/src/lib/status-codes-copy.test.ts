// ERR2A-01: every code the daemon derives from an HTTP status has copy.
import { describe, expect, it } from "vitest";

import { turnFailureCopy } from "./error-copy";

describe("status-derived turn failure copy", () => {
	for (const code of ["rate_limited", "quota_exhausted", "not_found", "bad_request", "overloaded", "request_refused", "provider_unavailable"]) {
		it(`names ${code} without calling it unrecognised`, () => {
			const copy = turnFailureCopy(code);
			expect(copy).not.toBeNull();
			expect(copy?.body).not.toContain("unrecognised");
		});
	}

	it("makes an exhausted quota a banner that names adding credit or switching models", () => {
		const copy = turnFailureCopy("quota_exhausted");
		expect(copy?.severity).toBe("banner");
		expect(copy?.body).toContain("Add credit");
	});
});
