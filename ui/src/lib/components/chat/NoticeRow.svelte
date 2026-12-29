<script lang="ts">
	// A line about messages the pane cannot show (TD-5201): an older chat's
	// log no longer reaching its start, older messages left out, or turns a
	// compaction folded into a summary. No one said it, so it is neither a
	// bubble nor an answer: one muted line, and a summary's own text folded
	// under it the way thinking is. A restore of files has its Undo here (TD-5585).
	import type { ChatMessage } from '../../chat-store';
	import { noticeCopy } from '../../chat-history';
	import { openUndo } from '../../rewind-store.svelte.js';
	import Disclosure from './Disclosure.svelte';
	import LoadPart from './LoadPart.svelte';

	let { message }: { message: ChatMessage } = $props();

	let expanded = $state(false);
	const copy = $derived(noticeCopy(message));
	const undo = $derived(message.undo);
</script>

<div class="notice" data-part="chat-notice notice" role="note" aria-label={copy}>
	<p class="line" data-part="chat-notice-line">
		{copy}
		{#if undo}
			<button
				type="button"
				data-part="chat-notice-undo button"
				title="Put the files back as they were before this restore"
				onclick={() => openUndo(undo.turnId, undo)}>Undo</button
			>
		{/if}
	</p>
	{#if message.notice === 'summarized' && message.text !== ''}
		<Disclosure {expanded} label="Summary" ontoggle={() => (expanded = !expanded)}>
			{message.text}
			<LoadPart {message} label="Show the whole summary" />
		</Disclosure>
	{:else if message.notice === 'truncated'}
		<LoadPart {message} label="Show older messages" />
	{/if}
</div>

<style>
	.notice {
		width: 100%;
		padding: var(--space-2) 0;
		color: var(--color-ink-muted);
		font-size: var(--text-sm);
	}

	.line {
		margin: 0;
		padding-bottom: var(--space-2);
		border-bottom: var(--border-width) dashed var(--color-hairline);
		text-align: center;
		line-height: var(--leading-normal);
	}

	button {
		padding: 0;
		border: none;
		background: none;
		font: inherit;
		color: var(--color-ink);
		text-decoration: underline;
		cursor: pointer;
	}

	.notice :global(.fold) {
		margin-top: var(--space-2);
	}
</style>
