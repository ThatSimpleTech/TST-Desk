// Where a look shows the folder and the facts about the chat (TD-5567):
// Classic and Retro in the header, Modern on the line at the foot of the
// window. A test about the facts runs in each.

import FootLine from "../components/FootLine.svelte";
import TitleBar from "../components/TitleBar.svelte";
import type { LookId } from "./looks";

export const FACTS_BARS: [where: string, look: LookId, Bar: typeof TitleBar][] = [
	["the header, Classic", "classic", TitleBar],
	["the header, Retro", "retro", TitleBar],
	["the foot line, Modern", "modern", FootLine],
];
