<script lang="ts">
	// How the job on this reply ended (TD-5607): the card the engine made, a
	// title and at most one plain sentence. The title opens the Plan pane, which
	// has the rest: the tasks, a check that failed, what an earlier job left.
	// Below it stand the file with the result and how many changed (TD-5601).
	// Where nothing wakes the agent for what it waits for, there is a button. It
	// sends "Continue", which the engine reads as a go-ahead for the steps that wait.
	import type { TurnEnding } from '../../chat-message';
	import { canSend } from '../../chat-store';
	import { chat, continueTurn } from '../../chat-store.svelte.js';
	import { ws } from '../../connection-status.svelte.js';
	import { filesChanged } from '../../job-result';
	import { showChanges } from '../../job-result-store.svelte.js';
	import { sessionMachineUp } from '../../machines.svelte.js';
	import { showRightPane } from '../../right-pane.svelte.js';
	import { shellJobsFor } from '../../shell-jobs-store.svelte.js';
	import { cardTitle, goesOnByItself, hasMore, moreThings } from '../../turn-ending';
	import Icon from '../Icon.svelte';
	import ResultFile from './ResultFile.svelte';

	let { ending, messageId }: { ending: TurnEnding; messageId: string } = $props();
	const card = $derived(ending.card);
	const left = $derived(ending.left);
	// Once something came after it, the chat has gone on already.
	const newest = $derived(chat.messages[chat.messages.length - 1]?.id === messageId);
	const sendable = $derived(canSend(chat.sessionId, ws.state, sessionMachineUp(chat.sessionId)));

	function openPlan(): void {
		showRightPane('plan');
	}
</script>

{#if card !== null}
	<div class="ending" data-part="turn-ending" data-state={card.state} data-has={left?.result ? 'result' : undefined} role="note" aria-label="How the job ended">
		{#if hasMore(ending)}
			<button type="button" class="open" data-part="turn-ending-open" aria-label={`${cardTitle(card.state)}. Open the tasks`} onclick={openPlan}>
				<span class="title" data-part="turn-ending-title title">{cardTitle(card.state)}</span>
				<span class="arrow" data-part="turn-ending-arrow" aria-hidden="true"><Icon name="chevron-down" size={14} /></span>
			</button>
		{:else}
			<p class="title" data-part="turn-ending-title title">{cardTitle(card.state)}</p>
		{/if}
		{#if card.line !== null}<p class="line" data-part="turn-ending-line">{card.line}</p>{/if}
		{#if card.more > 0}
			<button type="button" class="more" data-part="turn-ending-more" onclick={openPlan}>{moreThings(card.more)}</button>
		{/if}
		{#if left?.result}<ResultFile path={left.result} />{/if}
		{#if left && left.changed > 0}
			<button type="button" class="more" data-part="turn-ending-more" onclick={() => showChanges(left)}>{filesChanged(left.changed)}</button>
		{/if}
		{#if card.state === 'waiting' && newest && !goesOnByItself(card, shellJobsFor(chat.sessionId))}
			<button type="button" class="go" data-part="turn-ending-go button" disabled={!sendable} onclick={continueTurn}>It's finished, go on</button>
		{/if}
	</div>
{/if}

<style>
	.ending {
		margin: var(--space-3) 0 var(--space-1);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}
	.ending[data-has='result'] {
		padding: var(--space-2) var(--space-3);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		background: var(--color-lifted);
	}
	.ending:is([data-state='needs_you'], [data-state='waiting'], [data-state='not_finished']) {
		padding: var(--space-2) var(--space-3);
		border: 1px solid var(--color-hairline);
		border-left: 3px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		background: var(--color-lifted);
	}
	.ending:is([data-state='needs_you'], [data-state='not_finished'], [data-has='result']) {
		color: var(--color-ink);
	}
	.ending[data-state='needs_you'] {
		border-left-color: var(--color-ask);
	}
	.ending[data-state='not_finished'] {
		border-left-color: var(--color-err);
	}
	p {
		margin: 0;
	}
	button {
		font: inherit;
		color: inherit;
		cursor: pointer;
	}
	.title {
		font-weight: var(--weight-semibold);
	}
	.open {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-2);
		width: 100%;
		padding: 0;
		border: 0;
		background: none;
		text-align: left;
	}
	/* With no box around it the arrow stands at the title, not at the far edge. */
	.ending:is([data-state='done'], [data-state='unchecked']) .open {
		width: auto;
		justify-content: flex-start;
	}
	.arrow {
		display: inline-flex;
		transform: rotate(-90deg);
		color: var(--color-ink-muted);
	}
	.line {
		margin-top: 2px;
		font-size: var(--text-base);
		overflow-wrap: anywhere;
	}
	.more {
		display: block;
		margin-top: var(--space-1);
		padding: var(--space-1) 0;
		border: 0;
		background: none;
		color: var(--color-ink-secondary);
		text-decoration: underline;
		text-underline-offset: 3px;
	}
	.go {
		display: block;
		margin: var(--space-2) 0 2px;
		padding: var(--space-1) var(--space-3);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-sunken);
		color: var(--color-ink);
	}
	.go:disabled {
		cursor: default;
		opacity: 0.5;
	}
</style>
