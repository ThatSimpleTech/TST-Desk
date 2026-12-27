<script lang="ts">
	// Settings → Audit (TD-5421): the audit log's tool calls (each with its
	// approval: who, from which device), approvals, decisions, judgments,
	// hook runs, network egress and model calls, filtered and
	// paged, with the hash chain check (TD-5420) at the top and an export
	// of every matching row. The daemon reads and checks; this shows what
	// it sent. Only this computer's own window may read it.
	import { onMount } from 'svelte';
	import {
		audit,
		auditRowKey,
		clearAuditFilters,
		exportAudit,
		loadAudit,
		loadMoreAudit,
		setAuditFilters,
		startAudit,
	} from '../audit.svelte.js';
	import {
		AUDIT_KINDS,
		AUDIT_KIND_LABEL,
		CHAIN_LABEL,
		dayEnd,
		dayOf,
		dayStart,
		lastDayOf,
		nestAuditRows,
	} from '../audit';
	import type { AuditKind } from '../protocol';
	import { openInEditor } from '../open-file';
	import AuditRowItem from './AuditRowItem.svelte';
	import EmptyState from './EmptyState.svelte';
	import { look } from '../looks/store.svelte.js';

	// The dates shown are the ones the store applies: the pane can close and
	// open again while the filters stay (review round 1).
	const fromDay = $derived(dayOf(audit.filters.since));
	const toDay = $derived(lastDayOf(audit.filters.until));

	onMount(() => {
		startAudit();
		loadAudit();
	});

	function text(
		name: 'session_id' | 'tool' | 'decision' | 'approver' | 'allowed_by',
		e: Event,
	): void {
		setAuditFilters({ [name]: (e.currentTarget as HTMLInputElement).value });
	}

	function kind(e: Event): void {
		const value = (e.currentTarget as HTMLSelectElement).value;
		setAuditFilters({ kinds: value === '' ? [] : [value as AuditKind] });
	}

	function decisionClass(e: Event): void {
		const value = (e.currentTarget as HTMLSelectElement).value;
		setAuditFilters({ decision_class: value === '' ? null : (value as 'A' | 'B' | 'C') });
	}

	// A date still being typed (a year under 1000) changes nothing: setting the
	// filter would write a converted date back into the field mid-keystroke
	// (review round 4). An emptied field clears the filter.
	function typing(value: string): boolean {
		return value !== '' && dayStart(value) === null;
	}

	function from(e: Event): void {
		const value = (e.currentTarget as HTMLInputElement).value;
		if (typing(value)) return;
		setAuditFilters({ since: dayStart(value) });
	}

	function to(e: Event): void {
		const value = (e.currentTarget as HTMLInputElement).value;
		if (typing(value)) return;
		setAuditFilters({ until: dayEnd(value) });
	}

	function clear(): void {
		clearAuditFilters();
	}

	// The export path is in the daemon's own data folder, never free text.
	function reveal(path: string): void {
		void openInEditor(path);
	}
</script>

<div class="audit" data-part="settings-audit group-rows">
	{#if audit.status === 'computer_only'}
		<p class="note" data-part="settings-note notice" role="status">
			The audit log can be read only on the computer itself. Open Settings → Audit there.
		</p>
	{:else}
		{#if audit.chain !== null}
			<div class="chain chain--{audit.chain.status}" data-part="settings-chain" data-state={audit.chain.status} role="status" aria-label="Chain check">
				<strong>{CHAIN_LABEL[audit.chain.status]}</strong>
				<span>{audit.chain.detail}</span>
			</div>
		{/if}

		<details class="filters-fold" data-part="settings-filters-fold fold">
			<summary class="filters-summary" data-part="settings-filters-summary fold-summary">Filters</summary>
			<form class="filters" data-part="settings-filters" aria-label="Audit filters" onsubmit={(e) => e.preventDefault()}>
				<label>Kind
					<select data-part="field" value={audit.filters.kinds?.[0] ?? ''} onchange={kind}>
						<option value="">All</option>
						{#each AUDIT_KINDS as k (k)}<option value={k}>{AUDIT_KIND_LABEL[k]}</option>{/each}
					</select>
				</label>
				<label>Session
					<input data-part="field" value={audit.filters.session_id ?? ''} onchange={(e) => text('session_id', e)} />
				</label>
				<label>Tool
					<input data-part="field" value={audit.filters.tool ?? ''} onchange={(e) => text('tool', e)} />
				</label>
				<label>Class
					<select data-part="field" value={audit.filters.decision_class ?? ''} onchange={decisionClass}>
						<option value="">Any</option>
						<option value="A">A</option>
						<option value="B">B</option>
						<option value="C">C</option>
					</select>
				</label>
				<label>Decision
					<input
						data-part="field"
						value={audit.filters.decision ?? ''}
						placeholder="success, refused, deny…"
						onchange={(e) => text('decision', e)}
					/>
				</label>
				<label>Approver
					<input
						data-part="field"
						value={audit.filters.approver ?? ''}
						placeholder="phone, window, a device name…"
						onchange={(e) => text('approver', e)}
					/>
				</label>
				<label>Allowed by
					<input data-part="field" value={audit.filters.allowed_by ?? ''} onchange={(e) => text('allowed_by', e)} />
				</label>
				<label>From <input data-part="field" type="date" value={fromDay} onchange={from} /></label>
				<label>To <input data-part="field" type="date" value={toDay} onchange={to} /></label>
				<button class="button" data-part="settings-button button" type="button" onclick={clear}>Clear</button>
			</form>
		</details>

		{#if audit.error !== null}
			<p class="error" data-part="settings-error error" role="alert">{audit.error}</p>
		{/if}

		{#if audit.status === 'loading' && audit.rows.length === 0}
			<EmptyState compact body="Reading the audit log…" />
		{:else if audit.status === 'ready' && audit.rows.length === 0}
			<EmptyState compact body="No audit rows match these filters." />
		{:else}
			{#if look.current === 'retro'}
				<!-- The heads of the columns; each row says the same in words. -->
				<p data-part="settings-rows-head" aria-hidden="true">
					<span>Time</span><span>Kind</span><span>Class</span><span>What</span><span>Approval</span>
				</p>
			{/if}
			<ul class="rows" data-part="settings-rows list" aria-label="Audit rows">
				{#each nestAuditRows(audit.rows) as group (auditRowKey(group.row))}
					<AuditRowItem row={group.row} workers={group.workers} />
				{/each}
			</ul>
			{#if audit.nextCursor !== null}
				<button
					class="button"
					data-part="settings-button button"
					type="button"
					onclick={loadMoreAudit}
					disabled={audit.pending !== undefined}>Load more</button
				>
			{/if}
		{/if}

		{#if audit.sources.length > 1}
			<p class="hint" data-part="settings-hint hint">Read from {audit.sources.join(', ')}.</p>
		{/if}

		<div class="exports" data-part="settings-exports">
			<span class="hint" data-part="settings-hint hint">Export matching rows</span>
			<div class="export-buttons" data-part="settings-export-buttons actions">
				<button class="button" data-part="settings-button button" type="button" onclick={() => exportAudit('csv')} disabled={audit.exporting}
					>CSV</button
				>
				<button class="button" data-part="settings-button button" type="button" onclick={() => exportAudit('jsonl')} disabled={audit.exporting}
					>JSONL</button
				>
			</div>
			{#if audit.lastExport !== null}
				<button
					class="export-result"
					data-part="settings-export-result button"
					type="button"
					title={audit.lastExport.path}
					onclick={() => audit.lastExport && reveal(audit.lastExport.path)}
				>
					{audit.lastExport.rows}
					{audit.lastExport.rows === 1 ? 'row' : 'rows'} written ({CHAIN_LABEL[audit.lastExport.chain.status].toLowerCase()})
					to <span class="path" data-part="settings-path">{audit.lastExport.path}</span>
				</button>
			{/if}
		</div>
	{/if}
</div>

<style>
	.audit {
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
	}

	.chain {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		padding: var(--space-2) var(--space-3);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		font-size: var(--text-xs);
	}

	.chain--ok strong {
		color: var(--color-ok);
	}

	.chain--unsigned strong,
	.chain--unchecked strong {
		color: var(--color-warn);
	}

	.chain--broken {
		border-color: var(--color-err);
	}

	.chain--broken strong {
		color: var(--color-err);
	}

	.filters {
		display: flex;
		flex-wrap: wrap;
		align-items: flex-end;
		gap: var(--space-2) var(--space-3);
	}

	.filters label {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.filters input,
	.filters select {
		font-size: var(--text-xs);
		color: var(--color-ink);
		background: var(--color-sunken);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-2);
	}

	.rows {
		list-style: none;
		margin: 0;
		padding: 0;
	}

	.button {
		align-self: flex-start;
		font-size: var(--text-xs);
		color: var(--color-ink);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.button:hover:not(:disabled) {
		border-color: var(--color-control-hover);
	}

	.button:disabled {
		cursor: default;
		opacity: 0.5;
	}

	.note,
	.hint {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.error {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-err);
	}

	.exports {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		padding-top: var(--space-3);
		border-top: var(--border-width) solid var(--color-hairline);
	}

	.export-buttons {
		display: inline-flex;
		gap: var(--space-2);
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

	.path {
		font-family: var(--font-mono);
		word-break: break-all;
	}

	.filters-fold {
		margin-bottom: var(--space-2);
	}

	.filters-summary {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		cursor: pointer;
		margin-bottom: var(--space-2);
	}
</style>
