// Draws a message that is still being written (TD-5540).
//
// Drawing the whole text again for every piece made a 5,000-word answer end
// up to half a minute behind the model. Only the blocks that changed are drawn
// again, in practice the last one. A drawing is always what `renderMarkdown`
// gives for the whole text: the blocks are read together, so one that a later
// piece changes (a heading underlined late, a link defined at the end) is
// drawn again too, and from raw HTML that can stay open past its own block the
// rest is drawn as one.
//
// One block can be the whole answer (a file in a fence, a long table). So a
// drawing is followed by a rest in proportion to what it cost, and the pieces
// that come meanwhile are drawn together.

import type { Token } from "marked";
import { markdownBlocks, reachesOn, renderBlocks, renderMarkdown } from "./markdown";

/** The rest after a drawing, as a multiple of the time it took: at most a
 *  quarter of the window's time goes into drawing the reply. */
const REST = 3;

interface Drawn {
	/** The block these nodes show; null when they show all the rest. */
	readonly block: Token | null;
	readonly nodes: ChildNode[];
}

export class LiveMarkdown {
	private drawn: Drawn[] = [];
	/** The links the text defines, which any block may use. */
	private links = "";
	/** The newest text written, drawn when the rest is over. */
	private text = "";
	private restUntil = 0;
	private timer: ReturnType<typeof setTimeout> | undefined;

	constructor(private readonly el: HTMLElement) {}

	/** Show *text*, which is still being written: now, or after the rest. */
	write(text: string): void {
		this.text = text;
		if (this.timer !== undefined) return;
		const wait = this.restUntil - performance.now();
		if (wait <= 0) this.drawNewest();
		else this.timer = setTimeout(() => this.drawNewest(), wait);
	}

	private drawNewest(): void {
		this.timer = undefined;
		const start = performance.now();
		this.draw(this.text);
		// Asking for the height lays the text out, which is part of the cost.
		void this.el.offsetHeight;
		const end = performance.now();
		this.restUntil = end + REST * (end - start);
	}

	/** Draw nothing more: the message left the screen. */
	stop(): void {
		clearTimeout(this.timer);
		this.timer = undefined;
	}

	/** Draw *text*, or what of it is not on screen yet. */
	draw(text: string): void {
		const blocks = markdownBlocks(text);
		const links = JSON.stringify(blocks.links);
		const same = links === this.links ? this.unchanged(blocks) : 0;
		this.links = links;
		if (same === 0) this.el.replaceChildren();
		for (const old of this.drawn.splice(same)) for (const node of old.nodes) node.remove();
		for (let i = same; i < blocks.length; i++) {
			const rest = reachesOn(blocks[i]);
			const html = renderBlocks(rest ? blocks.slice(i) : [blocks[i]], this.el.hasChildNodes());
			this.append(rest ? null : blocks[i], html);
			if (rest) return;
		}
	}

	/** Show *text* as it stays. What was drawn on the way is kept when it is
	 *  the same, so nothing on screen moves. */
	finish(text: string): void {
		this.stop();
		const html = renderMarkdown(text);
		if (this.el.innerHTML !== html) this.el.innerHTML = html;
		this.drawn = [];
	}

	/** How many of the first blocks are on screen as they are. */
	private unchanged(blocks: Token[]): number {
		let same = 0;
		while (same < this.drawn.length && same < blocks.length) {
			const { block } = this.drawn[same];
			if (block === null || block.raw !== blocks[same].raw || block.type !== blocks[same].type) break;
			same += 1;
		}
		return same;
	}

	private append(block: Token | null, html: string): void {
		const template = document.createElement("template");
		template.innerHTML = html;
		const nodes = [...template.content.childNodes];
		this.el.append(...nodes);
		this.drawn.push({ block, nodes });
	}
}
