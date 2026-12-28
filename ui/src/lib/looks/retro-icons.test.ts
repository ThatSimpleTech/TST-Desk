// @vitest-environment jsdom
//
// The dot drawings of Retro (TD-5567): what an icon says by being full or empty.

import { afterEach, describe, expect, it } from "vitest";
import { mount, unmount } from "svelte";
import Icon from "../components/Icon.svelte";
import { RETRO_ICONS } from "./retro-icons";
import { setLook } from "./store.svelte.js";

let drawn: Record<string, unknown> | undefined;

function inks(filled: boolean): string[] {
	const target = document.createElement("div");
	drawn = mount(Icon, { target, props: { name: "star", filled } });
	return [...target.querySelectorAll("path")].map((path) => path.getAttribute("class")?.split(" ")[0] ?? "");
}

afterEach(() => {
	if (drawn) unmount(drawn);
	drawn = undefined;
});

describe("the star that filters the list", () => {
	it("is an outline on paper, so it does not look chosen before it is", () => {
		expect(RETRO_ICONS.star?.inks.map(({ ink }) => ink).sort()).toEqual(["line", "paper"]);
	});

	it("is filled while only starred chats are shown", () => {
		setLook("retro");
		expect(inks(false)).toContain("paper");
		expect(inks(true)).toContain("bright");
		expect(inks(true)).not.toContain("paper");
	});
});
