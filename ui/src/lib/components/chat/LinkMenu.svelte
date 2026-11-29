<script lang="ts">
	// The app's own menu for a link in a message (TD-5409, PKGUI-01). The
	// engine's link menu offered "Download Linked File", which made the
	// webview fetch the URL and write it to disk with no notice, and "Open
	// Link", which did nothing. This menu has the two things a link needs.
	import { tick } from "svelte";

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

	$effect(() => {
		void tick().then(() => menu?.querySelector<HTMLButtonElement>("button")?.focus());
	});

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

<svelte:document onkeydown={onKeydown} onpointerdown={onPointerDown} />

<div
	class="link-menu"
	role="menu"
	aria-label="Link"
	bind:this={menu}
	style="left: {x}px; top: {y}px;"
>
	<button type="button" role="menuitem" onclick={() => (onopen(url), onclose())}>Open in browser</button>
	<button type="button" role="menuitem" onclick={() => (oncopy(url), onclose())}>Copy link</button>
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
