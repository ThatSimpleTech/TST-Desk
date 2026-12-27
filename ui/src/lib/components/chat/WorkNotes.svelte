<script lang="ts">
	// The loop's own notes on a reply, behind one line (TD-5529): the goal it
	// set, each item that met it, each review round.
	import { isRunExpanded, toggleRun } from '../../reasoning-disclosure.svelte.js';
	import type { NotePart } from '../../reply-parts';
	import Disclosure from './Disclosure.svelte';
	import TodoNoteRow from './TodoNoteRow.svelte';

	let { messageId, notes }: { messageId: string; notes: readonly NotePart[] } = $props();

	const KEY = 'work-notes';
	const expanded = $derived(isRunExpanded(messageId, KEY));
</script>

<Disclosure
	part="chat-notes"
	{expanded}
	label={`Notes on the work · ${notes.length}`}
	plain
	ontoggle={() => toggleRun(messageId, KEY)}
>
	{#each notes as part, i (i)}
		{#if part.kind === 'todo'}<TodoNoteRow note={part.todo} />{:else}<TodoNoteRow goal={part.goal} />{/if}
	{/each}
</Disclosure>
