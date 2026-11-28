<script lang="ts">
	// APPROVE-01 (audit): an approval waiting behind an open modal is said
	// above it, so a card never waits unseen behind Settings or a dialog.
	// It names the chat and says how to reach the card; it decides nothing.
	import { onMount } from 'svelte';
	import { pending } from '../approval-store.svelte.js';
	import { chatLabel } from '../approval-context';
	import { modal, watchModals } from '../modal-open.svelte.js';
	import { sessions } from '../sessions.svelte.js';

	onMount(() => watchModals());

	let waitingIn = $derived(
		pending.length > 0 ? chatLabel(pending[0].sessionId, sessions.rows) : ''
	);
</script>

{#if modal.open && pending.length > 0}
	<p class="notice" role="status" aria-live="polite">
		{waitingIn} is waiting for approval{pending.length > 1 ? ` (${pending.length})` : ''}.
		Close this to review it.
	</p>
{/if}

<style>
	.notice {
		position: fixed;
		top: var(--space-3);
		left: 50%;
		transform: translateX(-50%);
		z-index: var(--z-alert);
		margin: 0;
		padding: var(--space-2) var(--space-4);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-full);
		box-shadow: var(--shadow-md);
		pointer-events: none;
		max-width: calc(100vw - 2 * var(--space-4));
	}
</style>
