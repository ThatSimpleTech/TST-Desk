<script lang="ts">
	// "4 files changed" at a job's end (TD-5601): each file, before and now.
	// Only to look at: putting files back is "Restore files to here" on the
	// message. What somebody else changed meanwhile stands apart and is not in
	// the number on the card.
	import { changes, closeChanges } from '../job-result-store.svelte.js';
	import { changeGroups, changeNote, filesChanged, shownPath } from '../job-result';
	import { modal } from '../modal';
	import DiffPreview from './DiffPreview.svelte';

	/** The rows come in parts: thousands at once would hold up the window. */
	const PART = 200;

	const title = $derived(filesChanged(changes.count));
	const groups = $derived(changeGroups(changes.files));
	let shown = $state(PART);

	$effect(() => {
		void changes.turnId;
		shown = PART;
	});

	function onKeydown(event: KeyboardEvent): void {
		if (event.key !== 'Escape') return;
		event.stopPropagation();
		closeChanges();
	}
</script>

{#if changes.open}
	<div
		class="overlay"
		data-part="changes-overlay overlay"
		role="dialog"
		tabindex="-1"
		aria-modal="true"
		aria-label={title}
		use:modal={{ onclose: closeChanges }}
		onkeydown={onKeydown}
	>
		<div class="card" data-part="changes dialog">
			<h2 class="title" data-part="changes-title dialog-title title">{title}</h2>
			{#if changes.error !== null}<p class="body" data-part="changes-body" role="alert">{changes.error}</p>{/if}
			{#each groups as group (group.id)}
				<section class="group" data-part="changes-group" data-state={group.id}>
					{#if group.title !== null}<h3 class="sub" data-part="changes-sub title">{group.title}</h3>{/if}
					<ul class="files" data-part="changes-files list">
						{#each group.files.slice(0, shown) as file (file.path)}
							<li class="file" data-part="changes-file row">
								<span class="path" data-part="changes-path">{shownPath(file.path)}</span>
								<span class="note" data-part="changes-note">{changeNote(file)}</span>
							</li>
						{/each}
					</ul>
					{#if group.files.length > shown}
						<button class="more" data-part="changes-more" type="button" onclick={() => (shown += PART)}
							>Show more ({group.files.length - shown} left)</button
						>
					{/if}
				</section>
			{/each}
			{#if changes.loading}<p class="body" data-part="changes-body" role="status">Looking at what changed…</p>{/if}
			{#if changes.diff !== ''}
				<div class="diff" data-part="changes-diff"><DiffPreview diff={changes.diff} /></div>
			{/if}
			{#if changes.cut}
				<p class="body" data-part="changes-body">The changes are cut short here; the list above is whole.</p>
			{/if}
			<div class="actions" data-part="changes-actions actions dialog-actions">
				<button class="btn" data-part="changes-button button" type="button" onclick={closeChanges}>Close</button>
			</div>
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
		box-sizing: border-box;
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
	.group {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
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
	.path {
		font-family: var(--font-mono);
		font-size: var(--text-sm);
		color: var(--color-ink);
		word-break: break-all;
	}
	.note {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}
	.body {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		line-height: 1.5;
	}
	.diff {
		max-width: 100%;
		overflow-x: auto;
	}
	.more {
		align-self: flex-start;
		padding: 0;
		border: 0;
		background: none;
		color: var(--color-ink-secondary);
		font: inherit;
		font-size: var(--text-sm);
		text-decoration: underline;
		cursor: pointer;
	}
	.actions {
		display: flex;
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
</style>
