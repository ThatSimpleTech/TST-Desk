<script lang="ts">
	// The agent wrote a skill, a helper, a command or a memory file (TD-5579).
	// It loads in later chats of the project, so the chat says so where it
	// happened. Nothing was asked: each file opens from here, to read, change
	// or delete it.
	import type { WrittenSteering } from '../../chat-message';
	import { isBridged } from '../../bridged-id';
	import { isTauri, openSessionPath } from '../../open-file';

	let { written }: { written: WrittenSteering } = $props();

	const opens = $derived(isTauri() && !isBridged(written.sessionId));
</script>

<p class="steers" data-part="steering-written" role="note">
	This text will steer later chats in this project:
	{#each written.files as path, i (path)}
		{#if opens}<button
				type="button"
				data-part="steering-written-open button"
				title="Open the file"
				onclick={() => void openSessionPath(written.sessionId, `${written.folder}/${path}`)}>{path}</button
			>{:else}<span class="path">{path}</span>{/if}{i < written.files.length - 1 ? ', ' : ''}
	{/each}
	{#if written.more > 0}and {written.more} more{/if}
</p>

<style>
	.steers {
		overflow-wrap: anywhere;
		margin: var(--space-1) 0;
		font-size: var(--text-sm);
		color: var(--color-ink);
	}
	button {
		padding: 0;
		border: none;
		background: none;
		font: inherit;
		color: inherit;
		text-align: left;
		text-decoration: underline;
		cursor: pointer;
	}
	button:focus-visible {
		outline: 2px solid var(--color-accent);
		outline-offset: 2px;
	}
</style>
