<script lang="ts">
	// A run of finished calls to one tool, folded into one row (TD-5522). It
	// opens to the calls, each with the fold it would have alone.
	import type { ToolBlock } from '../../chat-message';
	import { isRunExpanded, toggleRun } from '../../reasoning-disclosure.svelte.js';
	import { runLabel } from '../../reply-parts';
	import Disclosure from './Disclosure.svelte';
	import ToolFold from './ToolFold.svelte';

	let {
		messageId,
		name,
		blocks,
		complete,
	}: { messageId: string; name: string; blocks: readonly ToolBlock[]; complete: boolean } =
		$props();

	// The first call names the run: later ones join it while the turn goes on.
	const runId = $derived(blocks[0].toolCallId);
	const expanded = $derived(isRunExpanded(messageId, runId));
</script>

<Disclosure
	part="chat-tool-run"
	{expanded}
	label={runLabel(name, blocks)}
	plain
	ontoggle={() => toggleRun(messageId, runId)}
>
	{#each blocks as block (block.toolCallId)}
		<ToolFold {messageId} {block} {complete} />
	{/each}
</Disclosure>
