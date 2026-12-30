<script lang="ts">
	import { modal } from "../modal";
	// "Restore files to here" (TD-5125). Shows what changed after a message
	// and the diff a restore takes away, before anything is written. What
	// others changed too is listed apart, unticked: it stays as it is unless
	// the person ticks it. Edit and resend comes through here too, and resends
	// once the files are back; if the restore is refused or cancelled, the
	// edited text goes back to its row. A finished restore can be taken back
	// from here as well (TD-5585).
	import {
		closeRestore,
		confirmRestore,
		openUndo,
		resendWithoutRestoring,
		rewind,
	} from '../rewind-store.svelte.js';
	import { hasWork, restoredSummary, restoreLabel } from '../rewind';
	import { coversProject } from '../restore-groups';
	import { FreshPress } from '../fresh-press';
	import DiffPreview from './DiffPreview.svelte';
	import RestoreChoices from './RestoreChoices.svelte';

	let preview = $derived(rewind.preview);
	let empty = $derived(
		preview !== null && preview.files.length === 0 && (preview.git_state ?? []).length === 0,
	);
	let resending = $derived(rewind.resend !== null);
	let title = $derived(rewind.undo === null ? 'Restore files to here' : 'Undo this restore');

	// Restore stands where Cancel stood while the files were looked up. Cancel and
	// Close put the dialog away whatever it says, so they take every press (TD-5611).
	const press = new FreshPress();
	$effect.pre(() => {
		void rewind.phase;
		press.changed();
	});

	function undoResult(): void {
		const result = rewind.result;
		if (result === null) return;
		openUndo(result.turn_id, { seq: result.seq, gitState: result.git_state ?? [] });
	}

	function onKeydown(event: KeyboardEvent): void {
		if (event.key !== 'Escape') return;
		event.stopPropagation();
		closeRestore();
	}
</script>

{#if rewind.phase !== 'closed'}
	<div
		class="overlay"
		data-part="restore-overlay overlay"
		role="dialog"
		tabindex="-1"
		aria-modal="true"
		aria-label={title}
		use:modal={{ onclose: closeRestore }}
		onkeydown={onKeydown}
	>
		<div class="card" data-part="restore dialog">
			<h2 class="title" data-part="restore-title dialog-title title">{title}</h2>
			<p class="body" data-part="restore-body">
				{#if rewind.undo !== null}
					Puts the project's files back as they were just before the restore. The conversation stays as
					it is.
				{:else}
					Puts the project's files back as they were at this message{resending
						? ', then resends your edited message'
						: '. The conversation stays as it is'}.
				{/if}
			</p>
			{#if preview !== null}
				<p class="note" data-part="restore-note notice">
					{#if coversProject(preview)}
						Other folders and anything online stay as they are.
					{:else}
						For this message only the agent's own file edits are known: it is from before TST Desk could
						undo commands, or what was kept for it is gone. Anything a command changed stays as it is.
					{/if}
				</p>
			{/if}

			{#if rewind.phase === 'loading'}
				<p class="body" data-part="restore-body" role="status">Looking at what changed since…</p>
				<div class="actions" data-part="restore-actions actions dialog-actions">
					<button class="btn" data-part="restore-button button" type="button" onclick={closeRestore}>Cancel</button>
				</div>
			{:else if rewind.phase === 'error'}
				<p class="error" data-part="restore-error error" role="alert">{rewind.error}</p>
				{#if resending}
					<p class="body" data-part="restore-body">
						Your edited message is kept. Close goes back to it; you can also send it without
						restoring.
					</p>
				{/if}
				<div class="actions" data-part="restore-actions actions dialog-actions">
					<button class="btn" data-part="restore-button button" type="button" onclick={closeRestore}>Close</button>
					{#if resending}
						<button class="btn btn--primary" data-part="restore-button button button-primary" type="button" {@attach press.watch} onclick={resendWithoutRestoring}
							>Resend without restoring</button
						>
					{/if}
				</div>
			{:else if rewind.phase === 'done' && rewind.result !== null}
				<p class="done" data-part="restore-done success" role="status">
					{restoredSummary(rewind.result)}{rewind.resent
						? ' Your edited message was resent.'
						: resending
							? " Your edited message wasn't sent; it goes back to its edit box when you close this."
							: ''}
				</p>
				<div class="actions" data-part="restore-actions actions dialog-actions">
					{#if rewind.result.undo_point != null && !rewind.resent}
						<button class="btn" data-part="restore-button button" type="button" {@attach press.watch} onclick={undoResult}>Undo</button>
					{/if}
					<button class="btn btn--primary" data-part="restore-button button button-primary" type="button" {@attach press.watch} onclick={closeRestore}>Done</button>
				</div>
			{:else if empty}
				<p class="body" data-part="restore-body" role="status">
					{rewind.undo !== null
						? 'The files are as they were before the restore.'
						: preview !== null && coversProject(preview)
							? 'No change is known since this message.'
							: "The agent hasn't edited any files since this message."}
				</p>
				{#if preview !== null}<RestoreChoices {preview} />{/if}
				<div class="actions" data-part="restore-actions actions dialog-actions">
					<button class="btn" data-part="restore-button button" type="button" onclick={closeRestore}>Close</button>
					{#if resending}
						<button class="btn btn--primary" data-part="restore-button button button-primary" type="button" {@attach press.watch} onclick={resendWithoutRestoring}
							>Resend</button
						>
					{/if}
				</div>
			{:else if preview !== null}
				<RestoreChoices {preview} />
				{#if preview.diff !== ''}
					<h3 class="sub" data-part="restore-sub title">Changes to undo</h3>
					<div class="diff" data-part="restore-diff"><DiffPreview diff={preview.diff} /></div>
				{/if}
				{#if preview.diff_truncated}
					<p class="body" data-part="restore-body">The changes are cut short here; the list above is whole.</p>
				{/if}
				<div class="actions" data-part="restore-actions actions dialog-actions">
					<button class="btn" data-part="restore-button button" type="button" onclick={closeRestore}>Cancel</button>
					{#if resending}
						<button class="btn" data-part="restore-button button" type="button" {@attach press.watch} onclick={resendWithoutRestoring}
							>Resend without restoring</button
						>
					{/if}
					<button
						class="btn btn--primary"
						data-part="restore-button button button-primary"
						type="button"
						disabled={rewind.phase === 'restoring' || !hasWork(rewind)}
						{@attach press.watch}
						onclick={confirmRestore}>{rewind.phase === 'restoring' ? 'Restoring…' : restoreLabel(rewind)}</button
					>
				</div>
			{/if}
		</div>
	</div>
{/if}

<style>
	.overlay {
		position: fixed;
		inset: var(--notice-clear) 0 var(--stop-clear);
		z-index: var(--z-modal);
		display: grid;
		place-items: center;
		padding: var(--space-4);
		background: var(--color-scrim);
	}

	.card {
		width: min(44rem, 100%);
		max-height: 90vh;
		overflow-y: auto;
		background: var(--color-lifted);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-lg);
		box-shadow: var(--shadow-lg);
		padding: var(--space-5);
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
	}

	.title {
		margin: 0;
		font-size: var(--text-lg);
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
	}

	.sub {
		margin: 0;
		font-size: var(--text-sm);
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
	}

	.body,
	.note {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		line-height: 1.5;
	}

	.note {
		font-size: var(--text-xs);
	}

	.diff {
		max-width: 100%;
		overflow-x: auto;
	}

	.done {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ok);
	}

	.error {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-err);
	}

	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
		justify-content: flex-end;
	}

	.btn {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		padding: var(--space-2) var(--space-3);
		border-radius: var(--radius-md);
		border: 1px solid var(--color-hairline);
		background: transparent;
		color: var(--color-ink);
		cursor: pointer;
	}

	.btn:disabled {
		opacity: 0.5;
		cursor: default;
	}

	.btn--primary {
		background: var(--color-primary);
		border-color: var(--color-primary);
		color: var(--color-on-primary);
	}

	.btn--primary:hover:not(:disabled) {
		background: var(--color-primary-hover);
	}
</style>
