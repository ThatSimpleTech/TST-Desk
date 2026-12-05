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

<section class="bundle" aria-label="Support bundle">
	<p class="title">Support bundle</p>
	<p class="hint">
		A zip for whoever helps you with TST Desk: the Doctor report, versions, your settings and
		organisation policy with secrets hidden, the end of the logs (scrubbed again), the data
		folder's version stamp, the audit log's chain check, and the data folder's file names and
		sizes. No chats, audit log, keys or memory. You see the list before anything is saved.
	</p>

	{#if supportBundle.error}
		<p class="error" role="alert">{supportBundle.error}</p>
	{/if}

	{#if plan}
		<p class="hint">
			It will hold these {plan.entries.length} files ({formatBytes(total)} before compression):
		</p>
		<ul class="entries" aria-label="What the support bundle holds">
			{#each plan.entries as entry (entry.name)}
				<li>
					<code>{entry.name}</code>
					<span class="size">{formatBytes(entry.size_bytes)}</span>
					<span class="what">{entry.what}</span>
				</li>
			{/each}
		</ul>
		<div class="actions">
			<button class="btn btn--primary" type="button" disabled={supportBundle.saving} onclick={saveSupportBundle}
				>{supportBundle.saving ? 'Saving…' : 'Save this bundle'}</button
			>
			<button class="btn" type="button" disabled={supportBundle.saving} onclick={cancelSupportBundle}>Cancel</button>
		</div>
	{:else}
		<button class="btn" type="button" disabled={supportBundle.planning} onclick={planSupportBundle}
			>{supportBundle.planning ? 'Running Doctor…' : 'Save a support bundle…'}</button
		>
	{/if}

	{#if saved}
		<p class="done" role="status">
			Saved ({formatBytes(saved.size_bytes)}) to
			<button class="path" type="button" title="Open it" onclick={() => saved && reveal(saved.path)}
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
		border-radius: var(--radius-full);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
		margin-top: var(--space-2);
	}
	.btn--primary {
		color: var(--color-on-accent);
		background: var(--color-accent);
		border-color: var(--color-accent);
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
