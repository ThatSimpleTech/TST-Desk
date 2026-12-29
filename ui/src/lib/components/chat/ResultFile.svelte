<script lang="ts">
	// The file that holds a job's result, with Open (TD-5601): on the card at
	// the end, and beside "A first version is ready". One name and one button;
	// a line below only when something is in the way or a copy is coming.
	import { chat } from '../../chat-store.svelte.js';
	import { runAction, stateFor } from '../../downloads.svelte.js';
	import { resultName, resultRow, shownPath, type ResultPress } from '../../job-result';
	import { askForResult, openingKey, openings, placeOf } from '../../job-result-store.svelte.js';
	import { nameParts } from '../../sent-files';

	let { path }: { path: string } = $props();

	const sessionId = $derived(chat.sessionId ?? '');
	const opening = $derived(openings[openingKey(sessionId, path)]);
	const file = $derived(opening?.file ?? null);
	const row = $derived(resultRow(path, placeOf(sessionId), file === null ? null : { file, view: stateFor(file) }));
	const note = $derived(row.note ?? opening?.note ?? null);
	const name = $derived(resultName(path));
	const parts = $derived(nameParts(name));

	function press(what: ResultPress): void {
		if (what === 'ask' || what === 'folder') askForResult(path, what === 'folder');
		else if (file !== null) void runAction(file, what);
	}
</script>

<div class="result" data-part="result-file">
	<span class="name" data-part="result-file-name" title={shownPath(path)}
		><span class="head">{parts.head}</span>{#if parts.tail !== ''}<span class="tail">{parts.tail}</span>{/if}</span
	>
	{#if row.button !== null}
		{@const button = row.button}
		<button
			type="button"
			data-part="result-file-open button"
			aria-label={`${button.label}: ${name}`}
			disabled={opening?.asking === true}
			onclick={() => press(button.press)}>{button.label}</button
		>
	{/if}
</div>
{#if note !== null}<p class="note" data-part="result-file-note" role="status">{note}</p>{/if}

<style>
	.result {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-2);
		margin-top: var(--space-1);
		font-size: var(--text-base);
	}
	.name {
		display: flex;
		min-width: 0;
		white-space: pre;
	}
	.head {
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.tail {
		flex: none;
	}
	button {
		flex: none;
		padding: var(--space-1) var(--space-3);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-sunken);
		color: var(--color-ink);
		font: inherit;
		font-size: var(--text-sm);
		cursor: pointer;
	}
	button:disabled {
		cursor: default;
		opacity: 0.5;
	}
	.note {
		margin: 2px 0 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		overflow-wrap: anywhere;
	}
</style>
