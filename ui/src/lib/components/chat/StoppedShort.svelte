<script lang="ts">
	// TD-5428: the reply above announced a next step and the turn ended on it.
	// Say so, and let one press pick the work up. Continue is the same ordinary
	// message a stopped turn sends (TD-5417).
	let {
		offer,
		oncontinue,
	}: {
		/** This is still the last reply and no turn is running. */
		offer: boolean;
		/** Absent while nothing can be sent: the button waits, disabled. */
		oncontinue?: () => void;
	} = $props();
</script>

<div class="stopped-short">
	<span>Stopped after saying it would continue</span>
	{#if offer}
		<button type="button" disabled={oncontinue === undefined} onclick={() => oncontinue?.()}>
			Continue
		</button>
	{/if}
</div>

<style>
	.stopped-short {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: var(--space-3);
		margin-top: var(--space-2);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	button {
		padding: var(--space-1) var(--space-3);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-full);
		cursor: pointer;
		transition:
			color var(--transition-fast),
			border-color var(--transition-fast);
	}

	button:hover:not(:disabled) {
		color: var(--color-ink);
		border-color: var(--color-ink-muted);
	}

	button:focus-visible {
		outline: 2px solid var(--color-accent);
		outline-offset: 1px;
	}

	button:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}
</style>
