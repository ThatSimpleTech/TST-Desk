// What a reply sounds like (TD-5509): its words without the markup, in pieces
// short enough that the first is heard soon after the tap.
//
// The markdown is read by the same parser that draws it, so what is skipped is
// what you see as a code block, a table, a picture, a formula or a web address.

import { marked, type Token } from "marked";

const FIRST_MIN = 12; // the first piece may be short: it is what gets the voice going
const NEXT_MIN = 40; // later ones are joined up to this, so the voice sounds less choppy
const MAX_PIECE = 220;

const ADDRESS = /^(?:https?:\/\/|www\.|mailto:)\S+$/i;
const PICTOGRAPH = /[\p{Extended_Pictographic}\u{1F1E6}-\u{1F1FF}\u{1F3FB}-\u{1F3FF}\u200D\uFE0F]/gu;
const SHORT_FORM = /\b(?:Dr|Mrs?|Ms|St|vs|e\.g|i\.e)\.$/;
const COINS: Record<string, [string, string, string, string]> = {
	$: ["dollar", "dollars", "cent", "cents"],
	"€": ["euro", "euros", "cent", "cents"],
	"£": ["pound", "pounds", "penny", "pence"],
};
const SCALES: Record<string, string> = { K: "thousand", M: "million", B: "billion", T: "trillion" };

/** An amount in the order it is said: "$4.50" is "4 dollars 50", not "dollar four point five". */
function money(_all: string, sign: string, amount: string, scale?: string): string {
	const [one, many, smallOne, smallMany] = COINS[sign];
	if (scale) return `${amount} ${SCALES[scale.toUpperCase()] ?? scale} ${many}`;
	const [whole, small] = /^([\d,]+)\.(\d\d)$/.exec(amount)?.slice(1) ?? [amount, "00"];
	const cents = Number(small);
	if (whole === "0" && cents > 0) return `${cents} ${cents === 1 ? smallOne : smallMany}`;
	const said = `${whole} ${whole === "1" ? one : many}`;
	if (cents === 0) return said;
	return cents < 10 ? `${said} and ${cents} ${cents === 1 ? smallOne : smallMany}` : `${said} ${cents}`;
}

/** Signs the voice would say in the wrong order or by their own name. */
function spoken(text: string): string {
	return text
		.replace(/(^|[\s(])~(?=[$€£]?\d)/g, "$1about ")
		.replace(/([$€£])(\d[\d,]*(?:\.\d+)?)(?:\s?(thousand|million|billion|trillion|[KMBT])\b)?/gi, money)
		.replace(/(?<![\w.–-])(\d+(?:\.\d+)?)[–-](\d+(?:\.\d+)?)(?![\w–-]|\.\d)/g, (all, from: string, to: string) =>
			Number(from) < Number(to) ? `${from} to ${to}` : all,
		);
}

function words(tokens: Token[]): string {
	return tokens
		.map((token): string => {
			switch (token.type) {
				case "text":
				case "strong":
				case "em":
				case "del":
					return "tokens" in token && token.tokens ? words(token.tokens) : (token as { text: string }).text;
				case "escape":
				case "codespan":
					return token.text;
				case "link": {
					const label = words(token.tokens ?? []);
					return ADDRESS.test(label.trim()) ? "" : label;
				}
				case "br":
					return " ";
				default:
					return ""; // pictures, raw HTML, formulas
			}
		})
		.join("");
}

/** Each paragraph, heading and list item, in order. */
function blocks(tokens: Token[]): string[] {
	return tokens.flatMap((token): string[] => {
		switch (token.type) {
			case "paragraph":
			case "heading":
				return [words(token.tokens ?? [])];
			case "text":
				return [words([token])];
			case "blockquote":
				return blocks(token.tokens ?? []);
			case "list":
				return (token.items as { tokens: Token[] }[]).flatMap((item) => blocks(item.tokens));
			default:
				return []; // code, tables, rules, raw HTML
		}
	});
}

function cutLong(piece: string): string[] {
	const out: string[] = [];
	let rest = piece;
	while (rest.length > MAX_PIECE) {
		const reach = rest.slice(0, MAX_PIECE);
		let at = Math.max(...[", ", "; ", ": "].map((mark) => reach.lastIndexOf(mark)));
		if (at < MAX_PIECE / 3) at = reach.lastIndexOf(" ");
		if (at <= 0) at = MAX_PIECE - 1;
		out.push(rest.slice(0, at + 1).trim());
		rest = rest.slice(at + 1).trim();
	}
	return rest === "" ? out : [...out, rest];
}

/** The reply as pieces to be spoken one after the other. Empty when it is all code. */
export function speakable(markdown: string): string[] {
	const out: string[] = [];
	let held = "";
	for (const block of blocks(marked.lexer(markdown))) {
		const text = spoken(block.replace(PICTOGRAPH, "").replace(/\s+/g, " ").trim());
		if (!/[\p{L}\p{N}]/u.test(text)) continue;
		// Odd entries are the marks that ended the sentence before them.
		const split = text.split(/([.!?…]["'”’)\]]*)\s+/);
		for (let i = 0; i < split.length; i += 2) {
			let sentence = split[i] + (split[i + 1] ?? "");
			if (sentence === "") continue;
			// A heading or a list item with no mark of its own still ends there.
			if (i + 2 >= split.length && /[\p{L}\p{N}"'”’)\]]$/u.test(sentence) && !/[.!?…]["'”’)\]]*$/.test(sentence))
				sentence += ".";
			held = held === "" ? sentence : `${held} ${sentence}`;
			if (held.length < (out.length === 0 ? FIRST_MIN : NEXT_MIN) || SHORT_FORM.test(held)) continue;
			out.push(...cutLong(held));
			held = "";
		}
	}
	return held === "" ? out : [...out, ...cutLong(held)];
}
