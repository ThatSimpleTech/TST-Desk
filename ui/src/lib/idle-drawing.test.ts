// The window draws nothing while nothing happens. A smooth endless animation
// draws it 60 times a second for as long as a chat works or a voice loads,
// which costs a fifth of a core and more without a graphics card. Every
// endless one therefore moves in held steps, 15 or so a second: WebKit draws
// a step once and sleeps until the next (dot-pulse in app.css).

import { readFileSync, readdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const sources = readdirSync(SRC, { recursive: true, encoding: "utf8" })
	.filter((file) => /\.(css|svelte)$/.test(file))
	.map((file) => [file, readFileSync(resolve(SRC, file), "utf8")]);

/** Every animation without an end, as "file: value". */
const endless = sources.flatMap(([file, text]) =>
	[...text.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/animation:([^;}]*)/g)]
		.flatMap((match) => match[1].split(/,(?![^(]*\))/))
		.filter((one) => /\binfinite\b/.test(one))
		.map((one) => `${file}: ${one.trim().replace(/\s+/g, " ")}`),
);

describe("endless animations", () => {
	it("are found", () => {
		expect(endless.some((one) => one.includes("dot-pulse"))).toBe(true);
		expect(endless.some((one) => one.includes("modern-turns"))).toBe(true);
	});

	it("move in held steps", () => {
		expect(endless.filter((one) => !/\bstep-(end|start)\b|\bsteps\(/.test(one))).toEqual([]);
	});

	it("draw at most 20 steps a second", () => {
		const fast = endless.filter((one) => {
			const steps = Number(/steps\((\d+)/.exec(one)?.[1] ?? 0);
			const seconds = Number(/([\d.]+)s\b/.exec(one)?.[1] ?? 0);
			return steps / seconds > 20;
		});
		expect(fast).toEqual([]);
	});
});
