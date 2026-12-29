<script lang="ts">
	// Settings → About → "Undo" (TD-5585): its size on the disk, and "Free up".
	import { formatBytes } from '../data-backup.svelte';
	import { askToFree, freeUp, undoSpace, watchUndoSpace } from '../undo-space.svelte.js';

	$effect(watchUndoSpace);
</script>

<section class="undo" data-part="settings-undo group-rows" aria-label="Undo">
	<p class="title" data-part="settings-title title group-title">Undo</p>
	<p class="hint" data-part="settings-hint hint">
		To put files back, TST Desk keeps how they were at each message for 30 days, on this computer
		only.
		{#if undoSpace.size !== null}For all projects together this takes {formatBytes(undoSpace.size)}.{/if}
	</p>

	{#if undoSpace.error}
		<p class="error" data-part="settings-error error" role="alert">{undoSpace.error}</p>
	{/if}

	{#if undoSpace.asking}
		<p class="hint" data-part="settings-hint hint" role="status">
			Your files stay as they are now. What changed until now can't be put back after this, except
			the agent's own file edits in a project with git.
		</p>
		<div class="actions" data-part="settings-actions actions">
			<button class="btn btn--primary" data-part="settings-button button button-primary" type="button" onclick={freeUp}
				>Free up {formatBytes(undoSpace.size ?? 0)}</button
			>
			<button class="btn" data-part="settings-button button" type="button" onclick={() => askToFree(false)}>Cancel</button>
		</div>
	{:else}
		<button
			class="btn"
			data-part="settings-button button"
			type="button"
			disabled={undoSpace.busy || !undoSpace.size}
			onclick={() => askToFree(true)}>{undoSpace.busy ? 'Freeing up…' : 'Free up…'}</button
		>
	{/if}

	{#if undoSpace.freed !== null}
		<p class="hint" data-part="settings-done success" role="status">Freed {formatBytes(undoSpace.freed)}.</p>
	{/if}
</section>

<style>
	.undo {
		margin-top: var(--space-6);
		padding-top: var(--space-4);
		border-top: var(--border-width) solid var(--color-hairline);
	}
	.title {
		font-weight: var(--weight-medium);
		margin: 0;
	}
	.hint {
		color: var(--color-ink-secondary);
		font-size: var(--text-sm);
		line-height: 1.5;
		margin: var(--space-2) 0;
	}
	.error {
		color: var(--color-err);
		margin: var(--space-2) 0;
	}
	.actions {
		display: flex;
		gap: var(--space-2);
	}
	.btn {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
		margin-top: var(--space-2);
	}
	.btn--primary {
		color: var(--color-on-primary);
		background: var(--color-primary);
		border-color: var(--color-primary);
	}
	.btn:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}
</style>
