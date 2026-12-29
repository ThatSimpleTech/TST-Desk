<script lang="ts">
	// "Ask me / Work freely" for a scheduled job (TD-5586): a field of the form,
	// and on the card of a job the agent proposed. While approvals are off for
	// all chats, a job nobody chose for shows that.
	import { FREE_FOR_ALL, FREE_LINE, permissionLabel } from '../chat-permissions';
	import { freeClosed } from '../chat-permissions.svelte.js';
	import { mayAsk, shownChoice, type JobChoice, type ShownChoice } from '../job-permissions';
	import type { JobEntry } from '../protocol';
	import { settings } from '../settings.svelte.js';

	interface Props {
		choice: JobChoice;
		/** Who wrote the job. Left out for a new one: the person. */
		origin?: JobEntry['origin'];
		/** On a card: the select alone, named for a reader by its job. */
		job?: string;
		onpick: (choice: JobChoice) => void;
	}
	let { choice, origin, job, onpick }: Props = $props();

	const uid = $props.id();
	let shown = $derived(shownChoice(choice, settings.skipAllApprovals));
	let closed = $derived(choice === 'free' ? '' : freeClosed());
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
		aria-describedby={job === undefined ? `${uid}-line` : undefined}
		onchange={(e) => pick(e.currentTarget.value as ShownChoice)}
	>
		{#if shown === 'all' || agentsUnderSwitch}
			<option value="all">{FREE_FOR_ALL}</option>
		{/if}
		<option value="ask" disabled={!mayAsk(origin, settings.skipAllApprovals)}>{permissionLabel('ask')}</option>
		<option value="free" disabled={closed !== ''}>{permissionLabel('free')}</option>
	</select>
{/snippet}

{#if job !== undefined}
	<span class="card">{@render select()}</span>
{:else}
	<label class="field" data-part="scheduled-field form-field">
		<span data-part="field-label">Permissions</span>
		{@render select()}
		<span class="hint" data-part="scheduled-hint hint" id="{uid}-line">
			{#if shown === 'free'}{FREE_LINE}{:else if closed}{closed}{:else if shown === 'ask'}A run waits for you when it needs a yes.{/if}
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
		align-self: flex-start;
	}

	.card select {
		padding: var(--space-1) var(--space-2);
		font-size: var(--text-xs);
	}
</style>
