// TD-5185: the read-only line under each tier in Settings.
import { describe, it, expect } from "vitest";
import { cardLine, cardNote, imagesLine } from "./model-card";
import type { TierCard } from "./protocol";

const base: TierCard = {
	input_price: 2,
	output_price: 10,
	cache_read_price: 0.2,
	context_window: 1048576,
	max_output_tokens: 65536,
};

describe("cardLine", () => {
	it("shows the stored numbers as sent", () => {
		expect(cardLine(base)).toBe(
			"$2.00 in / $10.00 out per million, cache $0.20, 1048576 context",
		);
	});

	it("adds what storing costs when that has a price of its own", () => {
		const line = cardLine({ ...base, cache_write_price: 2.5 });
		expect(line).toContain("cache $0.20 (stored at $2.50), 1048576 context");
		expect(cardLine({ ...base, cache_write_price: null })).toBe(cardLine(base));
	});

	it("keeps sub-cent prices readable", () => {
		expect(cardLine({ ...base, input_price: 0.075, cache_read_price: 0.0075 })).toContain(
			"$0.075 in",
		);
	});
});

describe("cardNote", () => {
	it("says nothing before any refresh", () => {
		expect(cardNote(base)).toBeNull();
	});

	it("names a miss and says the values are from config", () => {
		const note = cardNote({
			...base,
			card: "not_listed",
			detail: "https://openrouter.ai/api/v1 does not list x/y.",
		});
		expect(note).toContain("does not list x/y");
		expect(note).toContain("from config.yaml");
	});

	it("marks values that came from the card", () => {
		expect(cardNote({ ...base, card: "ok" })).toBe("From the model card.");
		// TD-5197: a background refresh says what it changed.
		expect(
			cardNote({ ...base, card: "ok", detail: "Updated automatically: input price, model name." }),
		).toBe("From the model card. Updated automatically: input price, model name.");
	});

	it("says a card with no price left only the prices alone", () => {
		const note = cardNote({ ...base, card: "no_pricing", detail: "x publishes no price for y." });
		expect(note).toBe("The server lists no price; prices are from config.yaml.");
	});
});

describe("imagesLine (TD-5435)", () => {
	it("says nothing when the daemon did not say", () => {
		expect(imagesLine(base)).toBeNull();
	});

	it("says what an unset vision comes to, and where from", () => {
		expect(imagesLine({ ...base, vision: true, vision_source: "host" })).toContain(
			"Its server lists the model as taking images",
		);
		expect(imagesLine({ ...base, vision: true, vision_source: "name" })).toContain("vision_models");
		expect(imagesLine({ ...base, vision: false, vision_source: "unchecked" })).toContain(
			"Refresh from servers",
		);
		expect(imagesLine({ ...base, vision: false, vision_source: "none" })).toContain(
			"does not say",
		);
	});

	it("says when its server was asked and could not say", () => {
		expect(imagesLine({ ...base, vision: false, vision_source: "unlisted" })).toContain(
			"does not name this model",
		);
		expect(imagesLine({ ...base, vision: false, vision_source: "unreachable" })).toContain(
			"could not be asked",
		);
	});

	it("names config when the role sets vision itself", () => {
		expect(imagesLine({ ...base, vision: false, vision_source: "config" })).toBe(
			"Images: off, set by vision: false in config.yaml.",
		);
	});
});
