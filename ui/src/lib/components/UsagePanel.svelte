<script lang="ts">
	// Usage and cost pane (TD-1706).
	//
	// Presentational view over the rollups the daemon computed from the
	// audit store (TD-903 queries). Session / day / week buckets, each
	// broken out by tier, plus the JSONL and CSV exports — which are the
	// daemon's own TD-903 exporters, not a second serializer written here.
	//
	// Nothing on this screen is computed from spend the UI witnessed live:
	// the meter's running totals and this pane answer different questions,
	// and only the audit store can answer this one (AGENTS §6).
	import {
		usage,
		refreshUsage,
		selectBucket,
		exportUsage,
	} from '../usage.svelte.js';
	import { BUCKET_LABELS, USAGE_BUCKETS, formatTokens, groupByBucket, totalsFor } from '../usage';
	import { formatUsd } from '../cost-format.js';
	import { openInEditor } from '../open-file';
	import Icon from './Icon.svelte';
	import UsageGroupRow from './UsageGroupRow.svelte';
	import EmptyState from './EmptyState.svelte';

	let groups = $derived(groupByBucket(usage.rows, usage.bucket));
	let totals = $derived(totalsFor(groups));

	// The export path comes from the daemon's own data directory, never
	// from free text, so handing it to the OS opener is safe (TD-1201).
	function reveal(path: string): void {
		void openInEditor(path);
	}
</script>

<div class="usage-panel" data-part="usage">
	<div class="toolbar" data-part="usage-toolbar">
		<div class="buckets" data-part="usage-buckets tabs" role="tablist" aria-label="Rollup period">
			{#each USAGE_BUCKETS as bucket (bucket)}
				<button
					role="tab"
					type="button"
					class="bucket"
					data-part="usage-bucket tab"
					class:bucket-active={usage.bucket === bucket}
					data-state={usage.bucket === bucket ? 'active' : undefined}
					aria-selected={usage.bucket === bucket}
					onclick={() => selectBucket(bucket)}
				>
					{BUCKET_LABELS[bucket]}
				</button>
			{/each}
		</div>
		<button
			class="action"
			data-part="usage-action button"
			type="button"
			title="Reload from the audit store"
			aria-label="Refresh usage"
			onclick={refreshUsage}
			disabled={usage.loading}><Icon name="clock" size={12} /></button
		>
	</div>

	{#if usage.error !== null}
		<p class="error" data-part="usage-error error" role="alert">{usage.error}</p>
	{/if}

	{#if usage.loading && !usage.loaded}
		<EmptyState compact body="Loading usage…" />
	{:else if groups.length === 0}
		<EmptyState title="No spend recorded yet" />
	{:else}
		<div class="totals" data-part="usage-totals">
			<span class="totals-label" data-part="usage-totals-label">{groups.length}
				{groups.length === 1 ? BUCKET_LABELS[usage.bucket].toLowerCase() : `${BUCKET_LABELS[usage.bucket].toLowerCase()}s`}</span>
			<span class="totals-figures" data-part="usage-totals-figures">
				<span class="tokens" data-part="usage-tokens">{formatTokens(totals.tokens)} tok</span>
				<span class="cost" data-part="usage-cost">{formatUsd(totals.cost)}</span>
			</span>
		</div>

		<ul class="groups" data-part="usage-groups list">
			{#each groups as group (group.key)}
				<UsageGroupRow bucket={usage.bucket} {group} />
			{/each}
		</ul>
	{/if}

	<div class="exports" data-part="usage-exports">
		<span class="exports-label" data-part="usage-exports-label">Export</span>
		<div class="exports-buttons" data-part="usage-exports-buttons actions">
			<button
				class="export"
				data-part="usage-export button"
				type="button"
				onclick={() => exportUsage('jsonl')}
				disabled={usage.exporting}>JSONL</button
			>
			<button
				class="export"
				data-part="usage-export button"
				type="button"
				onclick={() => exportUsage('csv')}
				disabled={usage.exporting}>CSV</button
			>
		</div>
		{#if usage.lastExport !== null}
			<button
				class="export-result"
				data-part="usage-export-result button"
				type="button"
				title={usage.lastExport.path}
				onclick={() => usage.lastExport && reveal(usage.lastExport.path)}
			>
				{usage.lastExport.rows}
				{usage.lastExport.rows === 1 ? 'call' : 'calls'} written to
				<span class="export-path" data-part="usage-export-path">{usage.lastExport.path}</span>
			</button>
		{/if}
	</div>
</div>

<style>
	.usage-panel {
		display: flex;
		flex-direction: column;
		height: 100%;
		min-height: 0;
		overflow-y: auto;
		padding: var(--space-3);
		gap: var(--space-3);
	}

	.toolbar {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-2);
	}

	.buckets {
		display: inline-flex;
		gap: var(--space-1);
	}

	.bucket {
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-ink-secondary);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
		transition: border-color var(--transition-fast);
	}

	.bucket:hover {
		border-color: var(--color-control-hover);
	}

	.bucket-active {
		color: var(--color-on-selected);
		background: var(--color-selected);
		border-color: var(--color-selected);
	}

	.action {
		display: inline-flex;
		align-items: center;
		background: transparent;
		border: 0;
		color: var(--color-ink-muted);
		padding: var(--space-1);
		border-radius: var(--radius-sm);
		cursor: pointer;
	}

	.action:hover:not(:disabled) {
		color: var(--color-ink);
		background: var(--color-sunken);
	}

	.action:disabled {
		cursor: default;
		opacity: 0.5;
	}

	.error {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-err);
	}

	.totals {
		display: flex;
		align-items: baseline;
		justify-content: space-between;
		gap: var(--space-3);
		padding-bottom: var(--space-2);
		border-bottom: var(--border-width) solid var(--color-hairline);
	}

	.totals-label {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.totals-figures {
		display: inline-flex;
		gap: var(--space-3);
		font-size: var(--text-xs);
	}

	.groups {
		list-style: none;
		margin: 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
	}

	.tokens,
	.cost {
		font-family: var(--font-mono);
	}

	.cost {
		color: var(--color-ink);
	}

	.exports {
		margin-top: auto;
		padding-top: var(--space-3);
		border-top: var(--border-width) solid var(--color-hairline);
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.exports-label {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.exports-buttons {
		display: inline-flex;
		gap: var(--space-2);
	}

	.export {
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		font-family: var(--font-mono);
		color: var(--color-ink);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.export:hover:not(:disabled) {
		border-color: var(--color-control-hover);
	}

	.export:disabled {
		cursor: default;
		opacity: 0.5;
	}

	.export-result {
		text-align: left;
		background: transparent;
		border: 0;
		padding: 0;
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		cursor: pointer;
	}

	.export-result:hover {
		color: var(--color-ink);
	}

	.export-path {
		font-family: var(--font-mono);
		word-break: break-all;
	}
</style>
