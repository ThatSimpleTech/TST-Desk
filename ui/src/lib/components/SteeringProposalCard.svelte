<script lang="ts">
	import { onMount, untrack } from 'svelte';
	// Steering proposal card (TD-5140): the agent's proposed edit to a
	// steering file as a diff. Accept, or Edit then Save, is the only thing
	// that writes it, and the daemon does the write; Reject writes nothing.
	import { cardAnswer } from '../card-answers';
	import { classifyDiffLine, diffLines } from '../entry-view';
	import { accept, dismiss, reject, saveEdit } from '../steering-proposal-store.svelte.js';
	import { actionTitle, type PendingSteeringProposal } from '../steering-proposal';
	import { isFolded, takePlace, unfold } from '../proposal-fold.svelte.js';
	import CardSign from './CardSign.svelte';
	import ProposalLine from './ProposalLine.svelte';

	interface Props {
		proposal: PendingSteeringProposal;
	}

	let { proposal }: Props = $props();

	// Several cards share one place: this one may be a line for now. A
	// component stays with its proposal, the bar keys them by it.
	untrack(() =>
		takePlace({ kind: 'proposal', id: proposal.proposalId, card: () => card, touched: () => draft !== null }, proposal.replaces),
	);
	const folded = $derived(isFolded(proposal.proposalId));
	let card: HTMLElement | undefined = $state();

	// The draft belongs to the proposal it was opened on: a fresh diff after
	// a stale Accept is a different proposal and starts from its own text.
	// It is kept: the card goes with its chat, and Accept would stand in the place
	// of Save (TD-5611).
	const kept = untrack(() =>
		cardAnswer(proposal.sessionId, `steering:${proposal.proposalId}`, proposal.file, { id: '', text: '' }),
	);
	let editing = $state<{ id: string; text: string } | null>(kept.was);
	$effect(() => kept.keep(editing));
	// A card the daemon no longer holds shows the diff, never the editor.
	const draft = $derived(
		proposal.open && editing !== null && editing.id === proposal.proposalId ? editing : null
	);

	// The live region is on the page before its text, so it is read.
	let announced = $state(false);
	onMount(() => {
		announced = true;
	});
	// APPROVE-01: a new card never takes focus; the composer keeps it while
	// the person types. Tab or a click reaches the card.

	function startEdit(): void {
		editing = { id: proposal.proposalId, text: proposal.file.after ?? '' };
	}

	function save(): void {
		if (draft === null) return;
		saveEdit(proposal, draft.text);
	}
</script>

<article class="card" data-part="steering-card card card-box" data-state={folded ? 'folded' : undefined} tabindex="-1" aria-label="Steering edit proposal" bind:this={card}>
	<p class="announce" data-part="steering-announce" role="status">{#if announced}The agent proposes an edit to an instructions file{/if}</p>
	{#if folded}
		<ProposalLine
			title="The agent proposes a steering edit"
			about={actionTitle(proposal.file)}
			icon="pencil"
			onopen={() => unfold(proposal.proposalId, card)}
		/>
	{:else}
		<header class="card-head" data-part="steering-card-head card-head">
			<CardSign name="ask" icon="pencil" />
			<span class="card-title" data-part="steering-card-title card-title title">The agent proposes a steering edit</span>
			{#if proposal.autonomy}
				<span class="badge" data-part="steering-badge badge">From an unattended run</span>
			{/if}
		</header>

		<p class="file-head" data-part="steering-file-head">
			<span class="file-action file-action--{proposal.file.action}" data-part="steering-file-action badge" data-state={proposal.file.action}>{actionTitle(proposal.file)}</span>
		</p>

		{#if draft === null}
			<pre class="code diff" data-part="steering-code code" aria-label={`Diff for ${proposal.file.path}`}>{#each diffLines(proposal.file.diff) as line}<span class="diff-line diff-line--{classifyDiffLine(line)}" data-part="steering-diff-line" data-state={classifyDiffLine(line)}>{line}</span>{'\n'}{/each}</pre>
		{:else}
			<label class="editor-label" data-part="steering-editor-label title field-label" for="steering-edit-{proposal.proposalId}">Edit {proposal.file.path}</label>
			<textarea
				id="steering-edit-{proposal.proposalId}"
				class="editor"
				data-part="steering-editor field"
				aria-label={`Edit ${proposal.file.path}`}
				value={draft.text}
				oninput={(e) => (editing = { id: proposal.proposalId, text: e.currentTarget.value })}
			></textarea>
		{/if}

		{#if proposal.notice}
			<p class="notice" data-part="steering-notice notice" role="status">{proposal.notice}</p>
		{/if}

		<footer class="card-actions" data-part="steering-card-actions card-actions actions">
			{#if !proposal.open}
				<button class="btn btn--quiet" data-part="steering-button button button-quiet" type="button" onclick={() => dismiss(proposal)}>Dismiss</button>
			{:else if draft === null}
				<button class="btn btn--accept" data-part="steering-accept button button-primary" type="button" onclick={() => accept(proposal)}>Accept</button>
				<button class="btn btn--quiet" data-part="steering-button button button-quiet" type="button" onclick={startEdit}>Edit</button>
				<button class="btn btn--reject" data-part="steering-reject button" type="button" onclick={() => reject(proposal)}>Reject</button>
			{:else}
				<button class="btn btn--accept" data-part="steering-accept button button-primary" type="button" onclick={save}>Save</button>
				<button class="btn btn--quiet" data-part="steering-button button button-quiet" type="button" onclick={() => (editing = null)}>Cancel</button>
			{/if}
		</footer>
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
		border-left: var(--space-1) solid var(--color-warn);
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
		flex-shrink: 0;
	}

	.file-head {
		margin: 0;
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		word-break: break-all;
	}

	.file-action {
		font-weight: var(--weight-semibold);
	}

	.file-action--create { color: var(--color-ok); }
	.file-action--replace { color: var(--color-warn); }

	.code {
		margin: 0;
		padding: var(--space-2) var(--space-3);
		background: var(--color-sunken);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		line-height: var(--leading-normal);
		white-space: pre-wrap;
		word-break: break-word;
	}

	/* A long line goes on under itself, set in, as on a request for a yes. */
	.diff-line {
		display: inline-block;
		width: 100%;
		box-sizing: border-box;
		padding-left: 2ch;
		text-indent: -2ch;
	}
	.diff-line--add { color: var(--color-ok); }
	.diff-line--del { color: var(--color-err); }
	.diff-line--hunk { color: var(--color-accent); }
	.diff-line--meta { color: var(--color-ink-muted); font-weight: var(--weight-semibold); }
	.diff-line--context { color: var(--color-ink-secondary); }

	.editor-label {
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		color: var(--color-ink-secondary);
	}

	.editor {
		min-height: var(--space-16);
		padding: var(--space-2) var(--space-3);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		background: var(--color-ground);
		color: var(--color-ink);
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		line-height: var(--leading-normal);
		resize: vertical;
	}

	.editor:focus {
		outline: var(--focus-ring);
		outline-offset: 1px;
	}

	.notice {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-warn);
	}

	.card-actions {
		display: flex;
		flex-wrap: wrap;
		justify-content: flex-end;
		gap: var(--space-2);
	}

	.btn {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		padding: var(--space-2) var(--space-4);
		border: var(--border-width) solid transparent;
		border-radius: var(--radius-md);
		cursor: pointer;
	}

	.btn--accept {
		background: var(--color-primary);
		color: var(--color-on-primary);
	}

	.btn--accept:hover {
		background: var(--color-primary-hover);
	}

	.btn--quiet {
		background: transparent;
		color: var(--color-ink);
		border-color: var(--color-hairline);
	}

	.btn--quiet:hover {
		background: var(--color-sunken);
	}

	.btn--reject {
		background: transparent;
		color: var(--color-err);
		border-color: var(--color-err);
	}

	.btn--reject:hover {
		background: var(--color-err);
		color: var(--color-on-accent);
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
