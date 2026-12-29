<script lang="ts">
	// What a chat with "Ask me once, at the end" held for the end (TD-5593):
	// every command, file, question and plan it could not go on with, each with
	// Allow or No, and one button for all of it. The chat behind it can go on in
	// the meantime, and the answer joins it. The phone shows this same card, so
	// every choice is a full-size tap target.
	import { chatInView } from '../approval-context';
	import { projects } from '../projects.svelte.js';
	import { cardTitle } from '../held-asks';
	import { held } from '../held-asks-store.svelte.js';
	import { isFolded } from '../proposal-fold.svelte.js';
	import HeldAsksCard from './HeldAsksCard.svelte';

	// Another list is another card: what was set for the last one is not kept.
	const list = $derived(`${held.sessionId}:${held.asks.map((ask) => ask.id).join(' ')}`);
	const folded = $derived(isFolded('held'));
</script>

{#if held.asks.length > 0 && chatInView(projects.surface)}
	<footer class="held-bar" data-part={folded ? 'asks-bar question-bar bar-folded' : 'asks-bar question-bar bar'} aria-label={cardTitle(held.asks)}>
		{#key list}
			<HeldAsksCard />
		{/key}
	</footer>
{/if}

<style>
	.held-bar {
		display: flex;
		flex-direction: column;
		padding: var(--space-3) var(--space-4);
		border-top: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
		max-height: 60%;
		overflow-y: auto;
		flex-shrink: 0;
	}
</style>
