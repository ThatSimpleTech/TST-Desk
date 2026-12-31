<script lang="ts">
	// Whether a scheduled job asks before it acts (TD-5586): a field of the form,
	// and on the card of a job the agent proposed. While approvals are off for
	// all chats, a job nobody chose for shows that. A phone that may not skip approvals
	// can't let an agent's job follow that switch: the engine refuses it.
	import { FREE_FOR_ALL, FREE_LINE, permissionLabel } from '../chat-permissions';
	import { freeClosed, tickClosed } from '../chat-permissions.svelte.js';
	import { endsFreeNote, mayAsk, shownChoice, type JobChoice, type ShownChoice } from '../job-permissions';
	import type { JobEntry } from '../protocol';
	import { settings } from '../settings.svelte.js';

	interface Props {
		choice: JobChoice;
		/** Who wrote the job. Left out for a new one: the person. */
		origin?: JobEntry['origin'];
		/** On a card: the select alone, named for a reader by its job. */
		job?: string;
		/** Saving the form as it stands takes the job's leave off (`endsFree`). */
		ends?: boolean;
		onpick: (choice: JobChoice) => void;
	}
	let { choice, origin, job, ends = false, onpick }: Props = $props();

	let held = $derived<JobChoice>(ends && choice !== 'at_end' ? (origin === 'agent' ? 'ask' : '') : choice);
	let shown = $derived(shownChoice(held, settings.skipAllApprovals, origin));
	let closed = $derived(choice === 'free' && !ends ? '' : freeClosed());
	let noTick = $derived(shown === 'all' ? '' : tickClosed());
	let asks = $derived(mayAsk(origin, settings.skipAllApprovals));
	let agentsUnderSwitch = $derived(settings.skipAllApprovals && origin === 'agent');

	function pick(value: ShownChoice): void {
		onpick(value === 'all' ? '' : value);
	}
</script>

{#snippet select()}
	<select
		data-part="field job-permissions"
		value={shown}
		aria-label={job === undefined ? undefined : `Permissions: ${job}`}
		onchange={(e) => pick(e.currentTarget.value as ShownChoice)}
	>
		{#if shown === 'all' || agentsUnderSwitch}
			<option value="all" disabled={noTick !== ''}>{FREE_FOR_ALL}</option>
		{/if}
		<option value="ask" disabled={!asks}>{permissionLabel('ask')}</option>
		<option value="at_end" disabled={!asks}>{permissionLabel('at_end')}</option>
		<option value="free" disabled={closed !== ''}>{permissionLabel('free')}</option>
	</select>
{/snippet}

{#if job !== undefined}
	<span class="card">
		{@render select()}
		{#if noTick && shown !== 'free'}<span class="hint" data-part="scheduled-hint hint">{noTick}</span>{/if}
	</span>
{:else}
	<label class="field" data-part="scheduled-field form-field">
		<span data-part="field-label">Permissions</span>
		{@render select()}
		<span class="hint" data-part="scheduled-hint hint">
			{#if ends}{endsFreeNote(choice, shown === 'all')}{:else if shown === 'free'}{FREE_LINE}{:else if closed}{closed}{:else if shown === 'ask'}A run waits for you when it needs a yes.{:else if shown === 'at_end'}A run does what it can, ends, and lists what it needs from you.{/if}
		</span>
	</label>
{/if}

<style>
	.field {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.hint {
		font-size: var(--text-xs);
	}

	.hint:empty {
		display: none;
	}

	select {
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		padding: var(--space-2) var(--space-3);
	}

	.card {
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		gap: var(--space-1);
		color: var(--color-ink-secondary);
	}

	.card select {
		padding: var(--space-1) var(--space-2);
		font-size: var(--text-xs);
	}
</style>
