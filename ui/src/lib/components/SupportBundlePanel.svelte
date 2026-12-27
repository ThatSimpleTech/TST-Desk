<script lang="ts">
	// Settings → About → "Save a support bundle…" (TD-5425). The list of
	// what the zip holds comes from the daemon first; Save writes that one.
	import { formatBytes } from '../data-backup.svelte';
	import { openInEditor } from '../open-file';
	import {
		cancelSupportBundle,
		planSupportBundle,
		saveSupportBundle,
		startSupportBundle,
		supportBundle,
	} from '../support-bundle.svelte';

	startSupportBundle();

	let plan = $derived(supportBundle.plan);
	let saved = $derived(supportBundle.saved);
	let total = $derived(plan ? plan.entries.reduce((sum, e) => sum + e.size_bytes, 0) : 0);

	// The path is in the daemon's own exports folder, never free text.
	function reveal(path: string): void {
		void openInEditor(path);
	}
</script>

<section class="bundle" data-part="settings-bundle group-rows" aria-label="Support bundle">
	<p class="title" data-part="settings-title title group-title">Support bundle</p>
	<p class="hint" data-part="settings-hint hint">
		Exports diagnostics, redacted settings, and recent logs (no chats, keys, or memory). Previewed
		before saving.
	</p>

	{#if supportBundle.error}
		<p class="error" data-part="settings-error error" role="alert">{supportBundle.error}</p>
	{/if}

	{#if plan}
		<p class="hint" data-part="settings-hint hint">
			It will hold these {plan.entries.length} files ({formatBytes(total)} before compression):
		</p>
		<ul class="entries" data-part="settings-entries list" aria-label="What the support bundle holds">
			{#each plan.entries as entry (entry.name)}
				<li>
					<code>{entry.name}</code>
					<span class="size" data-part="settings-size">{formatBytes(entry.size_bytes)}</span>
					<span class="what" data-part="settings-what">{entry.what}</span>
				</li>
			{/each}
		</ul>
		<div class="actions" data-part="settings-actions actions">
			<button class="btn btn--primary" data-part="settings-button button button-primary" type="button" disabled={supportBundle.saving} onclick={saveSupportBundle}
				>{supportBundle.saving ? 'Saving…' : 'Save this bundle'}</button
			>
			<button class="btn" data-part="settings-button button" type="button" disabled={supportBundle.saving} onclick={cancelSupportBundle}>Cancel</button>
		</div>
	{:else}
		<button class="btn" data-part="settings-button button" type="button" disabled={supportBundle.planning} onclick={planSupportBundle}
			>{supportBundle.planning ? 'Running Doctor…' : 'Save a support bundle…'}</button
		>
	{/if}

	{#if saved}
		<p class="done" data-part="settings-done success" role="status">
			Saved ({formatBytes(saved.size_bytes)}) to
			<button class="path" data-part="settings-path button" type="button" title="Open it" onclick={() => saved && reveal(saved.path)}
				>{saved.path}</button
			>
		</p>
	{/if}
</section>

<style>
	.bundle {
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
	.entries {
		list-style: none;
		margin: var(--space-2) 0;
		padding: 0;
		font-size: var(--text-sm);
	}
	.entries li {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
		padding: var(--space-1) 0;
	}
	.size {
		color: var(--color-ink-muted);
	}
	.what {
		color: var(--color-ink-secondary);
		flex-basis: 100%;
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
	.done {
		margin: var(--space-3) 0 0;
		font-size: var(--text-sm);
	}
	.path {
		font-family: var(--font-mono);
		word-break: break-all;
		text-align: left;
		background: transparent;
		border: 0;
		padding: 0;
		color: var(--color-ink);
		cursor: pointer;
	}
</style>
