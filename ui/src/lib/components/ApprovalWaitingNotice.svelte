<script lang="ts">
	// APPROVE-01 (audit): an approval waiting behind an open modal is said
	// above it, so a card never waits unseen behind Settings or a dialog.
	// TD-5535: Review closes what is open and goes to the card; the notice
	// itself decides nothing. On a phone it is a strip across the top, and the
	// dialogs start below it (`--notice-clear`).
	import { onMount, tick } from 'svelte';
	import { pending } from '../approval-store.svelte.js';
	import { focusApprovalCard } from '../coworker-indicator';
	import { onePane } from '../layout-mode';
	import { closeAllModals } from '../modal';
	import { modal, watchModals } from '../modal-open.svelte.js';
	import { closePalette } from '../palette-store.svelte.js';
	import { showHome } from '../projects.svelte.js';

	onMount(() => watchModals());

	let shown = $derived(modal.open && pending.length > 0);
	let strip: HTMLElement | undefined = $state();
	/** Counts the window's changes of size: the strip is measured again. */
	let resized = $state(0);

	$effect(() => {
		void resized;
		const height = shown && onePane() ? (strip?.offsetHeight ?? 0) : 0;
		document.documentElement.style.setProperty('--notice-clear', `${height}px`);
		return () => document.documentElement.style.removeProperty('--notice-clear');
	});

	async function review(): Promise<void> {
		const card = pending[0]?.toolCallId;
		closeAllModals();
		closePalette();
		showHome();
		await tick();
		if (card !== undefined) focusApprovalCard(card);
	}
</script>

<svelte:window onresize={() => (resized += 1)} />

<!-- Always mounted: a live region that appears with its text is often not
     read. Some screen readers treat what is outside an open aria-modal
     dialog as inert; the visible notice still shows over it. -->
<div class="notice" data-part="approval-waiting-notice notice" class:notice--shown={shown} data-state={shown ? 'shown' : undefined} bind:this={strip} data-modal-live>
	<p class="words" data-part="approval-waiting-words" role="status" aria-live="polite">
		{#if shown}{pending.length === 1 ? '1 approval is' : `${pending.length} approvals are`} waiting{/if}
	</p>
	{#if shown}<button class="review" data-part="approval-waiting-review button" type="button" onclick={() => void review()}>Review</button>{/if}
</div>

<style>
	/* Visually hidden, not display:none: a hidden live region is not read. */
	.notice {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
		white-space: nowrap;
	}

	.notice--shown {
		display: flex;
		align-items: center;
		gap: var(--space-3);
		width: auto;
		height: auto;
		overflow: visible;
		clip-path: none;
		white-space: normal;
		position: fixed;
		top: var(--space-3);
		left: 50%;
		transform: translateX(-50%);
		z-index: var(--z-alert);
		padding: var(--space-2) var(--space-4);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		box-shadow: var(--shadow-md);
		max-width: calc(100vw - 2 * var(--space-4));
	}

	.words {
		margin: 0;
	}

	.review {
		flex: 0 0 auto;
		padding: var(--space-1) var(--space-3);
		font: inherit;
		color: var(--color-ink);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		cursor: pointer;
	}

	.review:hover {
		border-color: var(--color-control-hover);
	}

	@media (max-width: 639px), (pointer: coarse) and (max-device-height: 499px) {
		.notice--shown {
			top: 0;
			left: 0;
			right: 0;
			transform: none;
			justify-content: space-between;
			max-width: none;
			border-width: 0 0 var(--border-width);
			border-radius: 0;
		}

		.review {
			min-height: 44px;
		}
	}
</style>
