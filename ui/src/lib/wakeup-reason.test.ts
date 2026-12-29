// @vitest-environment jsdom
//
// How far an unattended run got is weighed in silence (TD-5607): the card doesn't say it.
import { flushSync, mount, unmount } from "svelte";
import { expect, it } from "vitest";
import WakeupCard from "./components/WakeupCard.svelte";
import { wakeup } from "./wakeup.svelte.js";

function shown(reason: string): string {
	const target = document.createElement("div");
	wakeup.summary = {
		type: "autonomy_summary",
		session_id: "s1",
		seq: 12,
		reason,
		branch: "tst/auto/importer",
		ledger_path: ".tst/autonomy/DECISIONS.md",
		changed: [],
		refusals: [],
		ledger_excerpt: "",
	};
	const card = mount(WakeupCard, { target });
	flushSync();
	const text = target.querySelector('[data-part="wakeup-reason"]')?.textContent ?? "";
	void unmount(card);
	wakeup.summary = null;
	return text;
}

it.each([
	"breaker:tests_red",
	"breaker:file_thrash",
	"breaker:no_dod_progress",
	"breaker:tool_loop",
	"breaker:no_semantic_progress",
	"breaker:drift",
])("says nothing of how the work got on (%s)", (reason) => {
	expect(shown(reason)).toBe("The run is waiting for you");
});

it.each(["definition of done met", "spend cap exceeded: 1.2 >= 1.0"])(
	"names what else ended the run (%s)",
	(reason) => {
		expect(shown(reason)).toBe(reason);
	},
);
