<script lang="ts">
	import { modal } from "../modal";
	// "Restore files to here" (TD-5125). Shows the files the agent changed
	// after a message and the diff a restore takes away, before anything is
	// written. Files changed by hand since are listed apart, unticked: they
	// stay as they are unless the person ticks them. Edit and resend comes
	// through here too, and resends once the files are back; if the restore is
	// refused or cancelled, the edited text goes back to its row.
	import {
		closeRestore,
		confirmRestore,
		resendWithoutRestoring,
		rewind,
		toggleHandEdited,
	} from '../rewind-store.svelte.js';
	import { changeLabel, handEdited, restoreCount, restoredSummary } from '../rewind';
	import DiffPreview from './DiffPreview.svelte';

	let preview = $derived(rewind.preview);
	let files = $derived(preview?.files ?? []);
	let byHand = $derived(handEdited(preview));
	let count = $derived(restoreCount(rewind));
	let resending = $derived(rewind.resend !== null);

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
		aria-label="Restore files to here"
		use:modal={{ onclose: closeRestore }}
		onkeydown={onKeydown}
	>
		<div class="card" data-part="restore dialog">
			<h2 class="title" data-part="restore-title dialog-title title">Restore files to here</h2>
			<p class="body" data-part="restore-body">
				Puts back the files the agent changed after this message{resending
					? ', then resends your edited message'
					: '. The conversation stays as it is'}.
			</p>
			<p class="note" data-part="restore-note notice">
				Only the agent's file edits are tracked. Anything a shell command changed stays as it is.
			</p>

			{#if rewind.phase === 'loading'}
				<p class="body" data-part="restore-body" role="status">Looking at what the agent changed…</p>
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
						<button class="btn btn--primary" data-part="restore-button button button-primary" type="button" onclick={resendWithoutRestoring}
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
					<button class="btn btn--primary" data-part="restore-button button button-primary" type="button" onclick={closeRestore}>Done</button>
				</div>
			{:else if files.length === 0}
				<p class="body" data-part="restore-body" role="status">The agent hasn't changed any files since this message.</p>
				<div class="actions" data-part="restore-actions actions dialog-actions">
					<button class="btn" data-part="restore-button button" type="button" onclick={closeRestore}>Close</button>
					{#if resending}
						<button class="btn btn--primary" data-part="restore-button button button-primary" type="button" onclick={resendWithoutRestoring}
							>Resend</button
						>
					{/if}
				</div>
			{:else}
				<ul class="files" data-part="restore-files list" aria-label="Files to restore">
					{#each files as file (file.path)}
						<li class="file" data-part="restore-file row" class:file--hand={file.hand_edited} data-state={file.hand_edited ? 'by-hand' : undefined}>
							{#if file.hand_edited}
								<label class="tick" data-part="restore-tick check-label">
									<input
										data-part="checkbox"
										type="checkbox"
										checked={rewind.ticked.includes(file.path)}
										onchange={() => toggleHandEdited(file.path)}
									/>
									<span class="path" data-part="restore-path">{file.path}</span>
								</label>
								<span class="note" data-part="restore-note">Changed by hand since. Left as it is unless ticked.</span>
							{:else}
								<span class="path" data-part="restore-path">{file.path}</span>
								<span class="note" data-part="restore-note">{changeLabel(file.change)}</span>
							{/if}
						</li>
					{/each}
				</ul>
				{#if byHand.length > 0}
					<p class="warn" data-part="restore-warn notice" role="note">
						{byHand.length === 1 ? '1 file was' : `${byHand.length} files were`} changed by hand
						after the agent's edits. Ticking one throws those changes away too.
					</p>
				{/if}
				<h3 class="sub" data-part="restore-sub title">Changes to undo</h3>
				{#if preview !== null && preview.diff !== ''}
					<div class="diff" data-part="restore-diff"><DiffPreview diff={preview.diff} /></div>
				{/if}
				{#if preview?.diff_truncated}
					<p class="body" data-part="restore-body">The diff is cut short here; every file above is still restored.</p>
				{/if}
				<div class="actions" data-part="restore-actions actions dialog-actions">
					<button class="btn" data-part="restore-button button" type="button" onclick={closeRestore}>Cancel</button>
					{#if resending}
						<button class="btn" data-part="restore-button button" type="button" onclick={resendWithoutRestoring}
							>Resend without restoring</button
						>
					{/if}
					<button
						class="btn btn--primary"
						data-part="restore-button button button-primary"
						type="button"
						disabled={rewind.phase === 'restoring' || count === 0}
						onclick={confirmRestore}
						>{rewind.phase === 'restoring'
							? 'Restoring…'
							: resending
								? `Restore ${count === 1 ? '1 file' : `${count} files`} and resend`
								: `Restore ${count === 1 ? '1 file' : `${count} files`}`}</button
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
	.warn,
	.note {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		line-height: 1.5;
	}

	.warn {
		color: var(--color-warn);
	}

	.note {
		font-size: var(--text-xs);
	}

	.files {
		list-style: none;
		margin: 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
	}

	.file {
		display: flex;
		flex-wrap: wrap;
		align-items: baseline;
		column-gap: var(--space-2);
	}

	.file--hand .path {
		color: var(--color-warn);
	}

	.tick {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
	}

	.path {
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		color: var(--color-ink);
		word-break: break-all;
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
