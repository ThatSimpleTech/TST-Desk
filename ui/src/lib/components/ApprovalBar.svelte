<script lang="ts">
	// Approval bar (TD-1007): the shell footer that hosts every pending
	// approval card. Renders nothing while there is nothing to decide, so the
	// panes keep the full height; a card appearing reserves the footer space.
	// JOURNEY2-10: off the chat surface the bar is a named chip that opens
	// the chat, never live Approve and Deny for a chat not on screen. So it is
	// while the list of chats lies over a narrow window (TD-5611).
	import { tick } from 'svelte';
	import { pending } from '../approval-store.svelte.js';
	import { chatInView, chatLabel } from '../approval-context';
	import { projects, showHome } from '../projects.svelte.js';
	import { APPROVALS, isFolded, unfold } from '../proposal-fold.svelte.js';
	import { sessions } from '../sessions.svelte.js';
	import ApprovalCard from './ApprovalCard.svelte';

	let inView = $derived(chatInView(projects.surface) && !projects.listOut);
	let waitingIn = $derived(
		pending.length > 0 ? chatLabel(pending[0].sessionId, sessions.rows) : ''
	);
	// Lines only: the bar is no share of the window then, just as high as they are.
	const folded = $derived(isFolded(APPROVALS));

	async function review(): Promise<void> {
		showHome();
		await tick();
		// The person asked for this card, whichever was open.
		if (pending.length > 0) await unfold(APPROVALS, undefined);
	}
</script>

{#if pending.length > 0}
	{#if inView}
		<footer class="approval-bar" data-part={folded ? 'approval-bar bar-folded' : 'approval-bar bar'} aria-label="Pending approvals" data-toasts-above>
			{#each pending as approval, index (`${approval.toolCallId}:${approval.revision ?? 0}`)}
				<ApprovalCard
					{approval}
					chat={chatLabel(approval.sessionId, sessions.rows)}
					count={pending.length > 1 ? `${index + 1} of ${pending.length}` : ''}
				/>
			{/each}
		</footer>
	{:else}
		<footer class="approval-chip" data-part="approval-strip bar" aria-label="Pending approvals" data-toasts-above>
			<p class="chip-text" data-part="approval-strip-text" role="status">
				{waitingIn} is waiting for approval{pending.length > 1 ? ` (${pending.length})` : ''}
			</p>
			<button class="chip-review" data-part="approval-strip-review button" type="button" onclick={() => void review()}>Review</button>
		</footer>
	{/if}
{/if}

<style>
	.approval-chip {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
		padding: var(--space-2) var(--space-4);
		border-top: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
		flex-shrink: 0;
	}

	.chip-text {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink);
	}

	.chip-review {
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.chip-review:hover {
		border-color: var(--color-control-hover);
	}

	.approval-bar {
		/* The cards' offsets are measured from here (INTERACT-02). */
		position: relative;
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

	/* The same on a small phone, or with the keyboard up. */
	@media (max-width: 639px) and (max-height: 699px) {
		.approval-bar {
			max-height: 60%;
		}
	}

	/* A phone on its side: 40 % left one line of the command to read. */
	@media (pointer: coarse) and (max-device-height: 499px) {
		.approval-bar {
			max-height: 60%;
		}
	}
</style>
