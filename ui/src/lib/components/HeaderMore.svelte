<script lang="ts">
	// "More" in Modern's header on a phone (TD-5567): Decisions and Doctor
	// behind one button, so the chat's name has the room. A menu as a keyboard
	// and a screen reader know it: the arrows, Home and End go through it,
	// Escape, Tab and Android's Back close it, and the focus returns to the
	// button. A dialog opened from here gives the focus back to it, too.
	import { tick } from 'svelte';
	import Icon from './Icon.svelte';
	import type { IconName } from '../icons';

	interface Entry {
		label: string;
		icon: IconName;
		run: () => void;
	}
	let { entries }: { entries: readonly Entry[] } = $props();

	let open = $state(false);
	let root: HTMLElement | undefined = $state();
	let opener: HTMLButtonElement | undefined = $state();

	function items(): HTMLButtonElement[] {
		return [...(root?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? [])];
	}

	async function show(at: 'first' | 'last'): Promise<void> {
		open = true;
		await tick();
		items().at(at === 'first' ? 0 : -1)?.focus();
	}

	/** The focus goes back first: what a choice opens remembers where it came from. */
	function close(): void {
		opener?.focus();
		open = false;
	}

	function choose(entry: Entry): void {
		close();
		entry.run();
	}

	function onOpenerKeydown(event: KeyboardEvent): void {
		if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
		event.preventDefault();
		void show(event.key === 'ArrowDown' ? 'first' : 'last');
	}

	function onMenuKeydown(event: KeyboardEvent): void {
		// Tab leaves the menu from its button, as from any other control.
		if (event.key === 'Tab') return close();
		const all = items();
		const at = all.indexOf(document.activeElement as HTMLButtonElement);
		if (event.key === 'Escape') close();
		else if (event.key === 'ArrowDown') all[(at + 1) % all.length]?.focus();
		else if (event.key === 'ArrowUp') all.at(at <= 0 ? -1 : at - 1)?.focus();
		else if (event.key === 'Home') all[0]?.focus();
		else if (event.key === 'End') all.at(-1)?.focus();
		else return;
		// The menu is the layer: Escape must not also stop the turn under it.
		event.preventDefault();
		event.stopPropagation();
	}

	/** A finger, a click without one (a screen reader sends it), or the focus
	 *  that went elsewhere. */
	function onOutside(event: Event): void {
		if (open && root !== undefined && event.target instanceof Node && !root.contains(event.target)) open = false;
	}

	/** Escape, or Android's Back, while nothing has the focus. */
	function onEscape(event: KeyboardEvent): void {
		if (!open || event.key !== 'Escape') return;
		close();
		event.preventDefault();
		event.stopPropagation();
	}
</script>

<svelte:document onpointerdown={onOutside} onclick={onOutside} onfocusin={onOutside} onkeydown={onEscape} />

<div class="more" data-part="header-more" bind:this={root}>
	<button
		class="opener"
		data-part="header-more-button header-button icon-button"
		type="button"
		title="More"
		aria-label="More"
		aria-haspopup="menu"
		aria-expanded={open}
		data-state={open ? 'on' : undefined}
		bind:this={opener}
		onclick={() => (open ? close() : void show('first'))}
		onkeydown={onOpenerKeydown}><Icon name="ellipsis" size={16} /></button
	>
	{#if open}
		<div class="menu" data-part="header-menu menu" role="menu" aria-label="More" tabindex="-1" onkeydown={onMenuKeydown}>
			{#each entries as entry (entry.label)}
				<button class="item" data-part="menu-item" type="button" role="menuitem" tabindex="-1" onclick={() => choose(entry)}>
					<Icon name={entry.icon} size={16} />
					{entry.label}
				</button>
			{/each}
		</div>
	{/if}
</div>

<style>
	.more {
		position: relative;
		display: flex;
	}

	.opener {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		flex: 1;
		border: none;
		background: transparent;
		color: var(--color-ink-secondary);
		border-radius: var(--radius-md);
		cursor: pointer;
	}

	/* Three dots, not three rings. */
	.opener :global(svg) {
		fill: currentColor;
	}

	.opener[aria-expanded='true'] {
		color: var(--color-ink);
	}

	.menu {
		position: absolute;
		top: 100%;
		right: 0;
		z-index: 20;
		display: flex;
		flex-direction: column;
		min-width: 11rem;
		padding: var(--space-1);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		box-shadow: var(--shadow-lg);
	}

	.item {
		display: flex;
		align-items: center;
		gap: var(--space-3);
		min-height: 44px;
		padding: 0 var(--space-3);
		font: inherit;
		font-size: var(--text-base);
		color: var(--color-ink);
		text-align: left;
		background: transparent;
		border: 0;
		border-radius: var(--radius-sm);
		cursor: pointer;
	}

	.item:hover,
	.item:focus-visible {
		background: var(--color-sunken);
	}
</style>
