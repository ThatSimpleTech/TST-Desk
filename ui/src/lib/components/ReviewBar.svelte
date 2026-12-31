<script lang="ts">
	// The Files pane's send bar for diff comments (TD-5132): every draft goes
	// to the agent as one message, or none of them do.
	import { discardDrafts, review, submitDrafts } from '../review-comments.svelte.js';
	import ConfirmButton from './ConfirmButton.svelte';

	let count = $derived(review.drafts.length);
	let waiting = $derived(review.waiting.length);
</script>

{#if count > 0 || waiting > 0 || review.notice}
	<div class="review-bar" data-part="review-bar bar" role="region" aria-label="Line comments to send">
		<span class="summary" data-part="review-summary" aria-live="polite">
			{#if count > 0}{count} {count === 1 ? 'comment' : 'comments'} ready{/if}
			{#if waiting > 0}
				<span class="waiting" data-part="review-waiting"
					>{waiting} {waiting === 1 ? 'comment' : 'comments'} sent, waiting for the agent to read
					{waiting === 1 ? 'it' : 'them'}</span
				>
			{/if}
		</span>
		{#if review.notice}<p class="notice" data-part="review-notice notice" role="alert">{review.notice}</p>{/if}
		<div class="actions" data-part="review-actions actions">
			<!-- Sent meanwhile, there is nothing left to ask about. -->
			{#key count === 0}
				<ConfirmButton
					label="Discard comments"
					question={`Discard ${count} ${count === 1 ? 'comment' : 'comments'}?`}
					confirmLabel="Discard"
					parts="review-button"
					disabled={count === 0}
					onconfirm={discardDrafts}
				/>
			{/key}
			<button
				type="button"
				class="btn btn--primary"
				data-part="review-button button button-primary"
				disabled={count === 0}
				onclick={submitDrafts}>Send comments to agent</button
			>
		</div>
	</div>
{/if}

<style>
	.review-bar {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: var(--space-2) var(--space-3);
		padding: var(--space-2) var(--space-4);
		border-top: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.summary {
		flex: 1;
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-1) var(--space-3);
	}

	.waiting {
		color: var(--color-ink-muted);
	}

	.notice {
		flex-basis: 100%;
		order: 3;
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-err);
	}

	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
	}

	/* ConfirmButton's as well: over its own rule, and under a look's. */
	:where(.actions) :global(button.btn.btn) {
		padding: var(--space-1) var(--space-3);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		background: var(--color-ground);
		color: var(--color-ink);
		font-size: var(--text-xs);
		cursor: pointer;
	}

	:where(.actions) button.btn--primary.btn {
		border-color: var(--color-primary);
		background: var(--color-primary);
		color: var(--color-on-primary);
	}

	:where(.actions) :global(button.btn.btn:disabled) {
		opacity: 0.5;
		cursor: default;
	}
</style>
