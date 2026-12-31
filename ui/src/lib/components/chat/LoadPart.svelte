<script lang="ts">
	// Asks for what a row leaves out (TD-5597): older messages, or the rest of a
	// long one.
	import type { ChatMessage } from '../../chat-store';
	import { loadPart } from '../../chat-store.svelte.js';

	let { message, label }: { message: ChatMessage; label: string } = $props();
</script>

{#if message.part !== undefined}
	<button
		class="more"
		data-part="chat-more button"
		type="button"
		disabled={message.loading === true}
		onclick={() => loadPart(message.id)}
	>
		{message.loading === true ? 'Loading' : label}
	</button>
{/if}

<style>
	.more {
		display: block;
		margin: var(--space-2) auto 0;
		padding: var(--space-1) var(--space-3);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		color: var(--color-ink);
		font: inherit;
		font-size: var(--text-sm);
		cursor: pointer;
	}
	.more:disabled {
		color: var(--color-ink-muted);
		cursor: default;
	}
	@media (pointer: coarse) {
		.more {
			min-height: 44px;
		}
	}
</style>
