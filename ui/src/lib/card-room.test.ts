// With large letters a phone has room for some ten letters in a row. Nothing in
// a card that asks may then leave the card: answers take a second row, and a
// long path is broken (TD-5575). The page itself is measured in pictures; jsdom
// lays nothing out, so this reads the rules.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const rule = (file: string, selector: string): string => {
	const sheet = readFileSync(`src/lib/components/${file}.svelte`, "utf8");
	const start = sheet.indexOf(`\n\t${selector} {`);
	expect(start, `${file} has ${selector}`).toBeGreaterThan(-1);
	return sheet.slice(start, sheet.indexOf("}", start));
};

describe("a card that asks, with large letters on a phone", () => {
	it.each(["ScheduleProposalCard", "MemoryProposalCard", "SteeringProposalCard", "FolderTrustCard", "WorkspaceTrustCard"])(
		"%s gives its answers a second row",
		(card) => {
			expect(rule(card, ".card-actions")).toContain("flex-wrap: wrap");
		},
	);

	it("breaks a folder's path in the facts of a job, and gives the column no width of its own", () => {
		expect(rule("ScheduleProposalCard", ".facts dd")).toContain("overflow-wrap: anywhere");
		expect(rule("ScheduleProposalCard", ".facts")).toContain("minmax(0, 1fr)");
	});

	it("puts the hint of the memory editor under the path", () => {
		const label = rule("MemoryProposalCard", ".editor-label");
		expect(label).toContain("flex-wrap: wrap");
		expect(label).toContain("overflow-wrap: anywhere");
	});

	it("keeps the note and the tick box above the answers when the focus comes to them, in Classic too", () => {
		const own = rule("ApprovalCard", "\t:global(:root[data-look='classic']) .card:first-child :is(.note, .remember input)");
		expect(own).toContain("scroll-margin-bottom: calc(var(--answers-height");
		for (const look of ["modern-chat", "retro"]) {
			expect(readFileSync(`src/lib/looks/${look}.css`, "utf8")).toMatch(/scroll-padding-bottom: \d+px/);
		}
	});
});
