<script lang="ts">
	// Plain text whose empty lines are parts of their own, so a look can say how
	// high one is (TD-5567). Untouched it reads and wraps as the text itself:
	// a span in the line, with the line breaks it stands for.
	let { text }: { text: string } = $props();

	// Odd pieces are the empty lines.
	const pieces = $derived(text.split(/(\n(?:[^\S\n]*\n)+)/));
</script>

{#each pieces as piece, i (i)}{#if i % 2 === 1}<span data-part="chat-gap">{piece}</span>{:else}{piece}{/if}{/each}
