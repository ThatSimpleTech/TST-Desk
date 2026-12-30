<script lang="ts">
	import { onMount, untrack } from 'svelte';
	// Schedule proposal card (TD-5263): a job the agent proposed. Save, or
	// Edit then Save, is the only thing that creates it, and the daemon does
	// the write; Dismiss schedules nothing. A change to a job there is shows the
	// job as it is beside it; a pause has Pause in the place of Save (TD-5602).
	// While approvals are off for all chats, a new job has the tick that lets it
	// follow that, empty: without the person's own tick the job asks.
	import AlertChannelNote from './AlertChannelNote.svelte';
	import { cardAnswer } from '../card-answers';
	import { tickClosed } from '../chat-permissions.svelte.js';
	import { dismissProposal, forget, save } from '../schedule-proposal-store.svelte.js';
	import {
		changeNotes,
		nextRunsCopy,
		titleCopy,
		whenCopy,
		type PendingScheduleProposal,
		type ScheduleEdit,
	} from '../schedule-proposal';
	import { isFolded, takePlace, unfold } from '../proposal-fold.svelte.js';
	import { settings } from '../settings.svelte.js';
	import CardSign from './CardSign.svelte';
	import ProposalLine from './ProposalLine.svelte';

	interface Props {
		proposal: PendingScheduleProposal;
	}

	let { proposal }: Props = $props();

	// Several cards share one place: this one may be a line for now. A
	// component stays with its proposal, the bar keys them by it.
	untrack(() =>
		takePlace({ kind: 'proposal', id: proposal.proposalId, card: () => card, touched: () => draft !== null || ticked === true }),
	);
	const folded = $derived(isFolded(proposal.proposalId));
	let card: HTMLElement | undefined = $state();

	// It is kept: the card goes with its chat, and Save would stand for the job as
	// it was proposed (TD-5611).
	const kept = untrack(() =>
		cardAnswer(
			proposal.sessionId,
			`schedule:${proposal.proposalId}`,
			[proposal.instruction, proposal.cadence, proposal.workspace],
			{ edits: false, instruction: '', cadence: '', ticked: false },
		),
	);
	let editing = $state<ScheduleEdit | null>(
		kept.was?.edits ? { instruction: kept.was.instruction, cadence: kept.was.cadence } : null,
	);
	let picked = $state(kept.was?.ticked ?? false);
	$effect(() => {
		const { instruction, cadence } = editing ?? { instruction: '', cadence: '' };
		kept.keep(editing || picked ? { edits: editing !== null, instruction, cadence, ticked: picked } : null);
	});
	const draft = $derived(proposal.open ? editing : null);
	const oneOff = $derived(proposal.cadence === null);
	const title = $derived(titleCopy(proposal));
	const was = $derived(proposal.change?.was ?? null);
	const pause = $derived(proposal.change?.stop ?? false);
	const hasTick = $derived(proposal.open && proposal.change === null && settings.skipAllApprovals);
	const mayTick = $derived(tickClosed() === '');
	const ticked = $derived(hasTick ? picked && mayTick : undefined);

	// The live region is on the page before its text, so it is read.
	let announced = $state(false);
	onMount(() => {
		announced = true;
	});
	// APPROVE-01: a new card never takes focus; the composer keeps it while
	// the person types. Tab or a click reaches the card.

	function startEdit(): void {
		editing = { instruction: proposal.instruction, cadence: proposal.cadence ?? '' };
	}
</script>

<article class="card" data-part="schedule-card card card-box" data-state={folded ? 'folded' : undefined} tabindex="-1" aria-label="Scheduled job proposal" bind:this={card}>
	<p class="announce" data-part="schedule-card-announce" role="status">{#if announced}{title}{/if}</p>
	{#if folded}
		<ProposalLine
			{title}
			about={proposal.instruction}
			icon="clock"
			onopen={() => unfold(proposal.proposalId, card)}
		/>
	{:else}
		<header class="card-head" data-part="schedule-card-head card-head">
			<CardSign name="ask" icon="clock" />
			<span class="card-title" data-part="schedule-card-title card-title title">{title}</span>
			<span class="badge" data-part="schedule-card-badge badge">Proposed by the agent in this chat</span>
		</header>

		{#if draft === null}
			<p class="instruction" data-part="schedule-card-instruction">{proposal.instruction}</p>
			<dl class="facts" data-part="schedule-card-facts pairs">
				{#if was !== null && was.instruction !== proposal.instruction}
					<dt>Text until now</dt>
					<dd class="until-now">{was.instruction}</dd>
				{/if}
				<dt>When</dt>
				<dd>{whenCopy(proposal)}</dd>
				{#if was !== null && whenCopy(was) !== whenCopy(proposal)}
					<dt>Time until now</dt>
					<dd>{whenCopy(was)}</dd>
				{/if}
				{#if !oneOff && proposal.nextRuns.length > 0}
					<dt>Next runs</dt>
					<dd>{nextRunsCopy(proposal).join(' · ')}</dd>
				{/if}
				<dt>Workspace</dt>
				<dd data-part="schedule-card-path">{proposal.workspace}</dd>
			</dl>
			{#each changeNotes(proposal) as note (note)}
				<p class="note" data-part="schedule-card-hint hint">{note}</p>
			{/each}
		{:else}
			<label class="field" data-part="schedule-card-field form-field">
				<span data-part="field-label">What it should do</span>
				<textarea
					data-part="field"
					rows="4"
					value={draft.instruction}
					oninput={(e) => (editing = { ...draft, instruction: e.currentTarget.value })}
				></textarea>
			</label>
			{#if !oneOff}
				<label class="field" data-part="schedule-card-field form-field">
					<span data-part="field-label">Cadence</span>
					<input
						data-part="field"
						type="text"
						value={draft.cadence}
						oninput={(e) => (editing = { ...draft, cadence: e.currentTarget.value })}
					/>
				</label>
			{/if}
		{/if}

		{#if hasTick}
			<label class="tick" data-part="schedule-card-tick check-label">
				<input
					data-part="checkbox"
					type="checkbox"
					checked={ticked}
					disabled={!mayTick}
					onchange={(e) => (picked = e.currentTarget.checked)}
				/>
				Run without approval prompts
			</label>
		{/if}

		{#if proposal.notice}
			<p class="notice" data-part="schedule-card-notice notice" role="status">{proposal.notice}</p>
		{/if}

		<footer class="card-actions" data-part="schedule-card-actions card-actions actions">
			{#if !proposal.open}
				<button class="btn btn--quiet" data-part="schedule-card-button button button-quiet" type="button" onclick={() => forget(proposal)}>Dismiss</button>
			{:else if draft === null}
				<button class="btn btn--accept" data-part="schedule-card-accept button button-primary" type="button" onclick={() => save(proposal, undefined, ticked)}>{pause ? 'Pause' : 'Save'}</button>
				{#if !pause}
					<button class="btn btn--quiet" data-part="schedule-card-button button button-quiet" type="button" onclick={startEdit}>Edit</button>
				{/if}
				<button class="btn btn--reject" data-part="schedule-card-reject button" type="button" onclick={() => dismissProposal(proposal)}>
					Dismiss
				</button>
			{:else}
				<button class="btn btn--accept" data-part="schedule-card-accept button button-primary" type="button" onclick={() => save(proposal, draft, ticked)}>Save</button>
				<button class="btn btn--quiet" data-part="schedule-card-button button button-quiet" type="button" onclick={() => (editing = null)}>Cancel</button>
			{/if}
		</footer>
		{#if proposal.open}
			<AlertChannelNote />
		{/if}
	{/if}
</article>

<style>
	.card {
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
		padding: var(--space-4);
		background: var(--color-ground);
		border: var(--border-width) solid var(--color-hairline);
		border-left: var(--space-1) solid var(--color-ask);
		border-radius: var(--radius-md);
		box-shadow: var(--shadow-sm);
	}

	.card:focus {
		outline: var(--focus-ring);
		outline-offset: 2px;
	}

	.card-head {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
		flex-wrap: wrap;
	}

	.card-title {
		font-size: var(--text-sm);
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
	}

	.badge {
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		padding: var(--space-1) var(--space-2);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-pill);
		color: var(--color-ink-secondary);
	}

	.instruction {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink);
		white-space: pre-wrap;
		overflow-wrap: anywhere;
	}

	.facts {
		display: grid;
		grid-template-columns: auto minmax(0, 1fr);
		gap: var(--space-1) var(--space-3);
		margin: 0;
		font-size: var(--text-xs);
	}

	.facts dt {
		color: var(--color-ink-secondary);
	}

	.facts dd {
		margin: 0;
		color: var(--color-ink);
		overflow-wrap: anywhere;
	}

	.until-now {
		white-space: pre-wrap;
	}

	.note {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.field {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.field textarea,
	.field input {
		font: inherit;
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-2);
	}

	.tick {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.tick:has(input:disabled) {
		color: var(--color-ink-muted);
	}

	.notice {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-warn);
	}

	.card-actions {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
	}

	.btn {
		font-size: var(--text-sm);
		padding: var(--space-1) var(--space-3);
		border-radius: var(--radius-sm);
		border: var(--border-width) solid var(--color-hairline);
		background: var(--color-ground);
		color: var(--color-ink);
		cursor: pointer;
	}

	.btn--accept {
		background: var(--color-primary);
		border-color: var(--color-primary);
		color: var(--color-on-primary);
	}

	.btn--quiet:hover,
	.btn--reject:hover {
		background: var(--color-lifted);
	}
	/* APPROVE-01: the card no longer takes focus, so it says it arrived. */
	.announce {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
		white-space: nowrap;
	}
</style>
