<script lang="ts">
	// Stop for the reply being read aloud, in the top bar of every page
	// (TD-5538). The one under the reply scrolls away, and the voice goes on
	// from page to page.
	//
	// A dialog covers the top bar and makes it inert, so the shell mounts a
	// second one, `overDialog`, that shows above the dialog. Mounted after every
	// dialog: Tab then finds it after the dialog's last control (modal.ts).
	import { modal } from '../modal-open.svelte.js';
	import { readAloud, stopReadAloud } from '../read-aloud.svelte.js';
	import Icon from './Icon.svelte';

	let { overDialog = false }: { overDialog?: boolean } = $props();

	const shown = $derived(readAloud.messageId !== null && (!overDialog || modal.open));
</script>

{#if shown}
	<button
		class="reading"
		class:over={overDialog}
		type="button"
		title={readAloud.speaking ? 'Stop reading the reply aloud' : 'Getting the voice ready. Click to stop'}
		data-modal-live={overDialog ? '' : undefined}
		data-modal-control={overDialog ? '' : undefined}
		onclick={stopReadAloud}
	>
		<Icon name="stop" size={12} filled />
		Stop reading
	</button>
{/if}

<style>
	.reading {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		flex-shrink: 0;
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-accent);
		background: transparent;
		border: var(--border-width) solid var(--color-accent);
		border-radius: var(--radius-full);
		padding: var(--space-1) var(--space-2);
		cursor: pointer;
		white-space: nowrap;
	}

	.reading:hover {
		background: color-mix(in srgb, var(--color-accent) 12%, transparent);
	}

	.reading:focus-visible {
		outline: 2px solid var(--color-accent);
		outline-offset: 2px;
	}

	/* Below the dialogs, clear of the approval notice at the top. */
	.over {
		position: fixed;
		bottom: var(--space-4);
		left: 50%;
		transform: translateX(-50%);
		z-index: var(--z-alert);
		padding: var(--space-2) var(--space-4);
		background: var(--color-lifted);
		box-shadow: var(--shadow-md);
	}

	.over:hover {
		background: color-mix(in srgb, var(--color-accent) 12%, var(--color-lifted));
	}
</style>
