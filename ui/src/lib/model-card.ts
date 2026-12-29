// TD-5185: the read-only line under each tier in Settings. Formats the
// numbers the daemon sent; it never works out a price of its own.
import type { TierCard } from "./protocol";

function dollars(value: number): string {
	return `$${value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
}

/** "$2.00 in / $10.00 out per million, cache $0.20, 1048576 context". */
export function cardLine(card: TierCard): string {
	const stored = card.cache_write_price ?? null;
	return (
		`${dollars(card.input_price)} in / ${dollars(card.output_price)} out per million, ` +
		`cache ${dollars(card.cache_read_price)}` +
		`${stored === null ? "" : ` (stored at ${dollars(stored)})`}, ${card.context_window} context`
	);
}

/** What a model that takes in less than 32,000 tokens at once is good for
 *  (TD-5595). Null for a larger one, and when nobody said how much it is. */
export function windowLine(tokens: number | null | undefined): string | null {
	if (!tokens || tokens >= 32_000) return null;
	const said = (Math.max(1, Math.floor(tokens / 1000)) * 1000).toLocaleString("en-US");
	const good = tokens < 12_000 ? "questions and single files" : "small jobs on a few files";
	return (
		`This model takes in ${said} tokens at once: good for ${good}. ` +
		"Long jobs and large projects go better from 32,000 up."
	);
}

/** What the last refresh did, or null when there was none this run. */
export function cardNote(card: TierCard): string | null {
	switch (card.card) {
		case null:
		case undefined:
			return null;
		case "ok":
			// TD-5197: a background refresh says what it changed.
			return card.detail ? `From the model card. ${card.detail}` : "From the model card.";
		case "no_pricing":
			return "The server lists no price; prices are from config.yaml.";
		case "no_slug":
			return "No model named, so no card. Values are from config.yaml.";
		default:
			return `Card not used: ${card.detail ?? card.card}. Values are from config.yaml.`;
	}
}

/** What an unset `vision` comes to for this role, and why (TD-5435). Null when
 *  the daemon did not say (an older one). */
export function imagesLine(card: TierCard): string | null {
	if (card.vision === undefined || card.vision_source === undefined) return null;
	const state = card.vision ? "on" : "off";
	switch (card.vision_source) {
		case "config":
			return `Images: ${state}, set by vision: ${card.vision} in config.yaml.`;
		case "host":
			return card.vision
				? "Images: on. Its server lists the model as taking images; vision is not set."
				: "Images: off. Its server lists the model without image input; vision is not set.";
		case "name":
			return "Images: on. The model's name is in vision_models; vision is not set.";
		case "none":
			return "Images: off. Its server does not say, and the name is not in vision_models; vision is not set.";
		case "unlisted":
			return "Images: off. Its server's list does not name this model; vision is not set.";
		case "unreachable":
			return "Images: off. Its server could not be asked; Refresh from servers tries again.";
		case "unchecked":
			return "Images: off until checked. Its server has not been asked yet; Refresh from servers asks it.";
	}
}
