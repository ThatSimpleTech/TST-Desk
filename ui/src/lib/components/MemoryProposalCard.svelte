<script lang="ts">
	import { onMount, untrack } from 'svelte';
	// Memory proposal card (TD-2402 / TD-2403): unified diff per file,
	// editable markdown, Accept writes via the store, Reject writes nothing.
	import { cardAnswer } from '../card-answers';
	import { classifyDiffLine, diffLines } from '../entry-view';
	import { accept, reject } from '../memory-proposal-store.svelte.js';
	import type { PendingMemoryProposal } from '../memory-proposal';
	import { isFolded, takePlace, unfold } from '../proposal-fold.svelte.js';
	import CardSign from './CardSign.svelte';
	import ProposalLine from './ProposalLine.svelte';

	interface Props {
		proposal: PendingMemoryProposal;
	}

	let { proposal }: Props = $props();

	// Several cards share one place: this one may be a line for now. A
	// component stays with its proposal, the bar keys them by it.
	untrack(() =>
		takePlace({ kind: 'proposal', id: proposal.proposalId, card: () => card, touched: () => edits !== null }),
	);
	const folded = $derived(isFolded(proposal.proposalId));
	let card: HTMLElement | undefined = $state();

	// What the user has typed, per file path — not the whole draft. The
	// proposal supplies the rest, so a card handed a different proposal
	// shows that one's text instead of a snapshot taken at mount. Tagged
	// with the proposal it belongs to; null means nothing typed yet.
	// It is kept: the card goes with its chat, and Accept would write the text as
	// it was proposed (TD-5611).
	const kept = untrack(() =>
		cardAnswer<{ id: string; text: Record<string, string> }>(
			proposal.sessionId,
			`memory:${proposal.proposalId}`,
			proposal.files,
			{ id: '', text: {} },
		),
	);
	let edits = $state(kept.was);
	$effect(() => kept.keep(edits));

	function typedText(): Record<string, string> {
		return edits !== null && edits.id === proposal.proposalId ? edits.text : {};
	}

	const drafts = $derived.by(() => {
		const typed = typedText();
		return Object.fromEntries(
			proposal.files.map((file) => [file.path, typed[file.path] ?? file.after ?? '']),
		);
	});

	function editDraft(path: string, value: string): void {
		edits = { id: proposal.proposalId, text: { ...typedText(), [path]: value } };
	}

	// The live region is on the page before its text, so it is read.
	let announced = $state(false);
	onMount(() => {
		announced = true;
	});
	// APPROVE-01: a new card never takes focus; the composer keeps it while
	// the person types. Tab or a click reaches the card.

	function actionLabel(action: string): string {
		if (action === 'create') return 'Create';
		if (action === 'delete') return 'Delete';
		return 'Replace';
	}

	function acceptDrafts(): void {
		accept(
			proposal,
			proposal.files.map((file) => ({ path: file.path, content: drafts[file.path] ?? '' })),
		);
	}
</script>

<article
	class="card"
	data-part="memory-card card card-box"
	data-state={folded ? 'folded' : undefined}
	tabindex="-1"
	aria-label="Memory proposal"
	bind:this={card}
>
	<p class="announce" data-part="memory-card-announce" role="status">{#if announced}The agent proposes a change to memory{/if}</p>
	{#if folded}
		<ProposalLine
			title="Remember this?"
			about={proposal.files.map((file) => file.path).join(', ')}
			icon="file"
			onopen={() => unfold(proposal.proposalId, card)}
		/>
	{:else}
		<header class="card-head" data-part="memory-card-head card-head">
			<CardSign name="ask" icon="file" />
			<span class="card-title" data-part="memory-card-title card-title title">Remember this?</span>
			<span class="badge" data-part="memory-card-badge badge">{proposal.files.length} file{proposal.files.length === 1 ? '' : 's'}</span>
		</header>

		<div class="files" data-part="memory-card-files">
			{#each proposal.files as file (file.path)}
				<section class="file" data-part="memory-card-file">
					<header class="file-head" data-part="memory-card-file-head">
						<span class="file-action file-action--{file.action}" data-part="memory-card-file-action badge" data-state={file.action}>{actionLabel(file.action)}</span>
						<span class="file-path" data-part="memory-card-file-path">{file.path}</span>
					</header>
					<pre class="code diff" data-part="memory-card-code code" aria-label={`Diff for ${file.path}`}>{#each diffLines(file.diff) as line}<span class="diff-line diff-line--{classifyDiffLine(line)}" data-part="memory-card-diff-line" data-state={classifyDiffLine(line)}>{line}</span>{'\n'}{/each}</pre>
					<label class="editor-label" data-part="memory-card-editor-label title field-label" for="memory-edit-{file.path}">
						Edit {file.path}
						<span class="editor-hint" data-part="memory-card-editor-hint hint">Empty deletes the file</span>
					</label>
					<textarea
						id="memory-edit-{file.path}"
						class="editor"
						data-part="memory-card-editor field"
						aria-label={`Edit ${file.path}`}
						value={drafts[file.path] ?? ''}
						oninput={(e) => editDraft(file.path, e.currentTarget.value)}
					></textarea>
				</section>
			{/each}
		</div>

		<footer class="card-actions" data-part="memory-card-actions card-actions actions">
			<button class="btn btn--accept" data-part="memory-card-accept button button-primary" type="button" onclick={acceptDrafts}>Accept</button>
			<button class="btn btn--reject" data-part="memory-card-reject button" type="button" onclick={() => reject(proposal)}>Reject</button>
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

	.files {
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
	}

	.file {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.file-head {
		display: flex;
		align-items: baseline;
		gap: var(--space-2);
	}

	.file-action {
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		flex-shrink: 0;
	}

	.file-action--create { color: var(--color-ok); }
	.file-action--replace { color: var(--color-warn); }
	.file-action--delete { color: var(--color-err); }

	.file-path {
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		color: var(--color-ink);
		word-break: break-all;
	}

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
		display: flex;
		flex-wrap: wrap;
		overflow-wrap: anywhere;
		align-items: baseline;
		justify-content: space-between;
		gap: var(--space-2);
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		color: var(--color-ink-secondary);
	}

	.editor-hint {
		font-weight: var(--weight-medium);
		color: var(--color-ink-muted);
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
