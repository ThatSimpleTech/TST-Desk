<script lang="ts">
	// Memory proposal bar (TD-2402): the shell footer that hosts the
	// distill card. Renders nothing while there is nothing to decide.
	import { pending } from '../memory-proposal-store.svelte.js';
	import { isFolded } from '../proposal-fold.svelte.js';
	import MemoryProposalCard from './MemoryProposalCard.svelte';

	// Lines only: the bar is no share of the window then, just as high as they are.
	const folded = $derived(pending.every((proposal) => isFolded(proposal.proposalId)));
</script>

{#if pending.length > 0}
	<footer class="memory-bar" data-part={folded ? 'memory-card-bar bar-folded' : 'memory-card-bar bar'} aria-label="Memory proposal" data-toasts-above>
		{#each pending as proposal (proposal.proposalId)}
			<MemoryProposalCard {proposal} />
		{/each}
	</footer>
{/if}

<style>
	.memory-bar {
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
		padding: var(--space-3) var(--space-4);
		border-top: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
		max-height: 40%;
		overflow-y: auto;
		flex-shrink: 0;
	}
</style>
