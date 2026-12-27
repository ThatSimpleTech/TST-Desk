<script lang="ts">
	// How the job on this reply ended (TD-5521): one line, and under it what is
	// left for the person or has not passed, each with its reason. What an
	// earlier job left comes last: it did not decide how this one ended. A turn
	// that was no job has no such line and only names steps of the list.
	import type { TurnEnding } from '../../chat-message';
	import { endingTitle, isCheck, listedBefore, needLabel } from '../../turn-ending';

	let { ending }: { ending: TurnEnding } = $props();
	const before = $derived(listedBefore(ending.before));
</script>

<div
	class="ending"
	data-part="turn-ending"
	data-outcome={ending.outcome}
	data-state={ending.outcome ?? undefined}
	role="note"
	aria-label={ending.outcome === null ? 'Steps on the list' : 'How the job ended'}
>
	{#if ending.outcome !== null}<p class="title" data-part="turn-ending-title title">{endingTitle({ outcome: ending.outcome })}</p>{/if}
	{#if ending.needs.length > 0 || ending.before.length > 0}
		<ul>
			{#each ending.needs as need, i (i)}
				<li>
					<span class="kind" data-part="turn-ending-kind">{needLabel(need)}:</span>
					{#if isCheck(need)}<code>{need.text}</code>{:else}{need.text}{/if}
					{#if need.reason}<span class="reason" data-part="turn-ending-reason">{need.reason}</span>{/if}
				</li>
			{/each}
			{#each before.checks as need, i (i)}
				<li>
					<span class="kind" data-part="turn-ending-kind">From before, has not passed:</span>
					<code>{need.text}</code>
					{#if need.reason}<span class="reason" data-part="turn-ending-reason">{need.reason}</span>{/if}
				</li>
			{/each}
			{#if before.open}
				<li><span class="kind" data-part="turn-ending-kind">Still open from before:</span> {before.open}</li>
			{/if}
		</ul>
	{/if}
</div>

<style>
	.ending {
		margin: var(--space-2) 0 var(--space-1);
		font-size: var(--text-sm);
		color: var(--color-ink-muted);
	}
	.title {
		margin: 0;
	}
	.ending[data-outcome='needs_you'] {
		padding: var(--space-2) var(--space-3);
		border: 1px solid var(--color-hairline);
		border-left: 3px solid var(--color-ask);
		border-radius: var(--radius-sm);
		background: var(--color-lifted);
		color: var(--color-ink);
	}
	.ending[data-outcome='needs_you'] .title {
		font-weight: var(--weight-semibold);
	}
	ul {
		margin: var(--space-1) 0 0;
		padding-left: var(--space-4);
	}
	li {
		overflow-wrap: anywhere;
	}
	li + li {
		margin-top: var(--space-1);
	}
	.kind,
	.reason {
		color: var(--color-ink-secondary);
	}
	.reason {
		display: block;
		white-space: pre-line;
	}
</style>
