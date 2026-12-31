<script lang="ts">
	// The loop's own notes on a reply, behind one line (TD-5529): the goal it
	// set, each review round. Once the job has ended, what the agent did after
	// its report stands there too, and gives the line its name (TD-5607).
	import { isRunExpanded, toggleRun } from '../../reasoning-disclosure.svelte.js';
	import type { NotePart, ReplyRow } from '../../reply-parts';
	import Disclosure from './Disclosure.svelte';
	import ThinkingFold from './ThinkingFold.svelte';
	import TodoNoteRow from './TodoNoteRow.svelte';
	import ToolFold from './ToolFold.svelte';
	import ToolRunFold from './ToolRunFold.svelte';

	let {
		messageId,
		notes,
		after = []
	}: { messageId: string; notes: readonly NotePart[]; after?: readonly ReplyRow[] } = $props();

	const KEY = 'work-notes';
	const expanded = $derived(isRunExpanded(messageId, KEY));
</script>

<Disclosure
	part="chat-notes"
	{expanded}
	label={after.length > 0 ? 'From the last check' : `Notes on the work · ${notes.length}`}
	plain
	ontoggle={() => toggleRun(messageId, KEY)}
>
	{#each after as row (row.index)}
		{#if row.kind === 'run'}
			<ToolRunFold {messageId} name={row.name} blocks={row.blocks} complete />
		{:else if row.part.kind === 'reasoning'}
			<ThinkingFold {messageId} index={row.index} part={row.part.thinking} complete />
		{:else if row.part.kind === 'tool'}
			<ToolFold {messageId} block={row.part.tool} complete />
		{/if}
	{/each}
	{#each notes as part, i (i)}
		{#if part.kind === 'todo'}<TodoNoteRow note={part.todo} />{:else}<TodoNoteRow goal={part.goal} />{/if}
	{/each}
</Disclosure>
