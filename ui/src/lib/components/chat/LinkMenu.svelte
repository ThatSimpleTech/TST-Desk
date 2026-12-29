<script lang="ts">
	// The app's own menu for a link in a message (TD-5409, PKGUI-01). The
	// engine's link menu offered "Download Linked File", which made the
	// webview fetch the URL and write it to disk with no notice, and "Open
	// Link", which did nothing. This menu has the two things a link needs.
	import { tick } from "svelte";
	import { placeMenu } from "../../link-menu.svelte";

	let {
		url,
		x,
		y,
		onopen,
		oncopy,
		onclose,
	}: {
		url: string;
		x: number;
		y: number;
		onopen: (url: string) => void;
		oncopy: (url: string) => void;
		onclose: () => void;
	} = $props();

	let menu: HTMLDivElement | undefined = $state();
	let place = $state({ left: 0, top: 0 });

	$effect(() => {
		place = { left: x, top: y };
		void tick().then(() => {
			if (menu === undefined) return;
			// On screen near an edge (review of TD-5409).
			const rect = menu.getBoundingClientRect();
			place = placeMenu(x, y, rect, { width: window.innerWidth, height: window.innerHeight });
			menu.querySelector<HTMLButtonElement>("button")?.focus({ preventScroll: true });
		});
	});

	/** Out of the message: its row is moved into place with a transform, and a
	 *  fixed box inside one is placed in the row, not in the window. The menu
	 *  stood far from the pointer, or out of sight, and focus on it scrolled
	 *  the chat, which closed it. */
	function inTheWindow(node: HTMLElement): { destroy: () => void } {
		document.body.append(node);
		return { destroy: () => node.remove() };
	}

	function onKeydown(event: KeyboardEvent): void {
		if (event.key === "Escape") {
			// The menu is the layer: the key stops here (TD-5406).
			event.preventDefault();
			onclose();
			return;
		}
		if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
		const items = [...(menu?.querySelectorAll<HTMLButtonElement>("button") ?? [])];
		const at = items.indexOf(document.activeElement as HTMLButtonElement);
		const next = event.key === "ArrowDown" ? (at + 1) % items.length : (at - 1 + items.length) % items.length;
		items[next]?.focus();
		event.preventDefault();
	}

	function onPointerDown(event: PointerEvent): void {
		if (menu !== undefined && !menu.contains(event.target as Node)) onclose();
	}
</script>

<!-- A scroll moves the link out from under the menu: it closes. -->
<svelte:document onkeydown={onKeydown} onpointerdown={onPointerDown} onscrollcapture={() => onclose()} />

<div
	class="link-menu"
	data-part="link-menu"
	role="menu"
	aria-label="Link"
	bind:this={menu}
	use:inTheWindow
	style="left: {place.left}px; top: {place.top}px;"
>
	<button data-part="menu-item" type="button" role="menuitem" onclick={() => (onopen(url), onclose())}>Open in browser</button>
	<button data-part="menu-item" type="button" role="menuitem" onclick={() => (oncopy(url), onclose())}>Copy link</button>
</div>

<style>
	.link-menu {
		position: fixed;
		z-index: var(--z-modal);
		display: flex;
		flex-direction: column;
		min-width: 10rem;
		padding: var(--space-1);
		background: var(--color-lifted);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		box-shadow: var(--shadow-md);
	}

	button {
		text-align: left;
		padding: var(--space-2) var(--space-3);
		color: var(--color-ink);
		background: transparent;
		border: 0;
		border-radius: var(--radius-sm);
		font: inherit;
		cursor: pointer;
	}

	button:hover,
	button:focus-visible {
		background: var(--color-sunken);
	}
</style>
