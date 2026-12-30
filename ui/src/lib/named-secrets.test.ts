import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, it } from "vitest";
import { withoutNamedSecrets } from "./named-secrets";

// The same cases as core/tests/test_named_secrets.py: one rule, in two languages (TD-5612).
const CASES = JSON.parse(
	readFileSync(resolve(process.cwd(), "../core/tests/fixtures/named_secrets.json"), "utf-8"),
) as { text: string; shown?: string }[];

it.each(CASES)("takes out a value by its name: $text", ({ text, shown = text }) => {
	expect(withoutNamedSecrets(text)).toBe(shown);
	expect(withoutNamedSecrets(shown)).toBe(shown);
});
