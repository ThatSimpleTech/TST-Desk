// UPGRADE-02: templates saved by a newer TST Desk are not listed here, and
// the pane says why instead of looking as if they were gone. Saving over
// them is refused with a reason the pane shows.

import { describe, expect, it } from "vitest";
import type { DaemonEventUnion } from "./protocol";
import {
	applyTemplateEvent,
	NEWER_TEMPLATES_NOTICE,
	type TemplateFlags,
	type TemplateFormState,
} from "./scheduled-template";
import { emptyDraft } from "./scheduled";

function state(): TemplateFormState {
	return {
		templates: [],
		templateId: "",
		templateName: "x",
		loading: true,
		error: null,
		templatesNotice: null,
		editingId: null,
		draft: emptyDraft(null),
	};
}

describe("templates saved by a newer version", () => {
	it("shows a notice in place of the missing templates", () => {
		const s = state();
		const flags: TemplateFlags = { templateSavePending: false, awaitingSource: false };
		const event = { type: "job_templates", seq: 1, templates: [], saved_by_newer: true };
		applyTemplateEvent(event as DaemonEventUnion, s, flags);
		expect(s.templatesNotice).toBe(NEWER_TEMPLATES_NOTICE);
		applyTemplateEvent({ ...event, saved_by_newer: false } as DaemonEventUnion, s, flags);
		expect(s.templatesNotice).toBeNull();
	});

	it("shows why a save was refused and ends the pending save", () => {
		const s = state();
		const flags: TemplateFlags = { templateSavePending: true, awaitingSource: false };
		const refused = {
			type: "error",
			seq: 1,
			code: "templates_newer",
			message: "Your templates were saved by a newer TST Desk.",
		};
		const out = applyTemplateEvent(refused as DaemonEventUnion, s, flags);
		expect(out.handled).toBe(true);
		expect(flags.templateSavePending).toBe(false);
		expect(s.error).toContain("newer TST Desk");
	});
});
