<script lang="ts">
	// One audit row (TD-5421): what happened, when, in which session, a tool
	// call's approval (outcome, who, from which device, when), and the file
	// it was read from. Presentational: the row is the daemon's,
	// shown as sent; the detail opens on demand.
	//
	// A delegate or workflow call holds its workers' rows (TD-5423): shut by
	// default, a toggle says how many, and they open indented under it.
	import type { AuditRow } from '../protocol';
	import type { AuditGroup } from '../audit';
	import AuditRowItem from './AuditRowItem.svelte';
	import {
		APPROVAL_OUTCOME_LABEL,
		AUDIT_KIND_LABEL,
		approvalText,
		approverText,
		formatAuditTime,
	} from '../audit';

	let { row, workers = [] }: { row: AuditRow; workers?: AuditGroup[] } = $props();
	let open = $state(false);
	let showWorkers = $state(false);
	const workerCount = $derived(
		`${workers.length} worker ${workers.length === 1 ? 'row' : 'rows'}`
	);
	// A tool call's approval, on its line: who decided it and from which device.
	const approval = $derived(row.kind === 'tool_call' ? approvalText(row) : '');
	const details = $derived(Object.entries(row.detail).filter(([, v]) => v !== null && v !== ''));
</script>

<li class="row" data-part="audit-entry row" data-kind={row.kind}>
	<button class="line" data-part="audit-entry-line row-button" type="button" aria-expanded={open} onclick={() => (open = !open)}>
		<span class="time" data-part="audit-entry-time">{formatAuditTime(row.ts)}</span>
		<span class="kind" data-part="audit-entry-kind">{AUDIT_KIND_LABEL[row.kind]}</span>
		{#if row.decision_class !== null}<span class="class" data-part="audit-entry-class">Class {row.decision_class}</span>{/if}
		<span class="summary" data-part="audit-entry-summary">{row.summary}</span>
		{#if approval !== ''}<span class="approval" data-part="audit-entry-approval">{approval}</span>{/if}
	</button>
	{#if workers.length > 0}
		<button
			class="workers-toggle"
			data-part="audit-entry-workers-toggle button"
			type="button"
			aria-expanded={showWorkers}
			onclick={() => (showWorkers = !showWorkers)}>{showWorkers ? 'Hide' : 'Show'} {workerCount}</button
		>
	{/if}
	{#if open}
		<dl class="detail" data-part="audit-entry-detail pairs">
			<dt>Session</dt>
			<dd>{row.session_id}</dd>
			{#if row.decision !== null}<dt>Outcome</dt><dd>{row.decision}</dd>{/if}
			{#if row.approval_outcome !== null}
				<dt>Approval</dt>
				<dd>{APPROVAL_OUTCOME_LABEL[row.approval_outcome] ?? row.approval_outcome}</dd>
			{/if}
			{#if row.approver_kind !== null}<dt>Approver</dt><dd>{approverText(row)}</dd>{/if}
			{#if row.approval_ts !== null}<dt>Decided</dt><dd>{formatAuditTime(row.approval_ts)}</dd>{/if}
			{#if row.allowed_by !== null}<dt>Allowed by</dt><dd>{row.allowed_by}</dd>{/if}
			{#if row.tool_call_id !== null}<dt>Tool call</dt><dd>{row.tool_call_id}</dd>{/if}
			{#if row.worker_id}<dt>Worker run</dt><dd>{row.worker_id}</dd>{/if}
			{#if row.parent_call_id}<dt>Started by call</dt><dd>{row.parent_call_id}</dd>{/if}
			{#if row.spawned_runs}<dt>Started worker runs</dt><dd>{row.spawned_runs}</dd>{/if}
			{#each details as [name, value] (name)}
				<dt>{name}</dt>
				<dd>{value}</dd>
			{/each}
			<dt>Recorded in</dt>
			<dd>{row.source}, row {row.id}</dd>
		</dl>
	{/if}
	{#if showWorkers && workers.length > 0}
		<ul class="workers" data-part="audit-entry-workers list" aria-label="Worker rows">
			{#each workers as worker (`${worker.row.source}:${worker.row.kind}:${worker.row.id}`)}
				<AuditRowItem row={worker.row} workers={worker.workers} />
			{/each}
		</ul>
	{/if}
</li>

<style>
	.row {
		border-bottom: var(--border-width) solid var(--color-hairline);
	}

	.line {
		display: flex;
		align-items: baseline;
		gap: var(--space-3);
		width: 100%;
		text-align: left;
		background: transparent;
		border: 0;
		padding: var(--space-2) 0;
		color: var(--color-ink);
		font-size: var(--text-xs);
		cursor: pointer;
	}

	.line:hover {
		background: var(--color-sunken);
	}

	.time,
	.class {
		font-family: var(--font-mono);
		color: var(--color-ink-secondary);
		white-space: nowrap;
	}

	.kind {
		color: var(--color-ink-muted);
		white-space: nowrap;
	}

	.approval {
		color: var(--color-ink-secondary);
		white-space: nowrap;
	}

	.summary {
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
		min-width: 0;
	}

	.workers-toggle {
		margin: 0 0 var(--space-2) var(--space-3);
		padding: 0;
		border: 0;
		background: transparent;
		color: var(--color-ink-secondary);
		font-size: var(--text-xs);
		cursor: pointer;
	}

	.workers-toggle:hover {
		color: var(--color-ink);
	}

	.workers {
		list-style: none;
		margin: 0;
		padding: 0 0 0 var(--space-4);
		border-left: var(--border-width) solid var(--color-hairline);
	}

	.workers > :global(.row:last-child) {
		border-bottom: 0;
	}

	.detail {
		display: grid;
		grid-template-columns: max-content 1fr;
		gap: var(--space-1) var(--space-3);
		margin: 0;
		padding: 0 0 var(--space-2) var(--space-3);
		font-size: var(--text-xs);
	}

	.detail dt {
		color: var(--color-ink-secondary);
	}

	.detail dd {
		margin: 0;
		font-family: var(--font-mono);
		word-break: break-all;
		white-space: pre-wrap;
	}
</style>
