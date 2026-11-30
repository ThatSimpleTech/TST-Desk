<script lang="ts">
	// One audit row (TD-5421): what happened, when, in which session, and
	// the file it was read from. Presentational: the row is the daemon's,
	// shown as sent; the detail opens on demand.
	import type { AuditRow } from '../protocol';
	import { AUDIT_KIND_LABEL, formatAuditTime } from '../audit';

	let { row }: { row: AuditRow } = $props();
	let open = $state(false);
	const details = $derived(Object.entries(row.detail).filter(([, v]) => v !== null && v !== ''));
</script>

<li class="row" data-kind={row.kind}>
	<button class="line" type="button" aria-expanded={open} onclick={() => (open = !open)}>
		<span class="time">{formatAuditTime(row.ts)}</span>
		<span class="kind">{AUDIT_KIND_LABEL[row.kind]}</span>
		{#if row.decision_class !== null}<span class="class">Class {row.decision_class}</span>{/if}
		<span class="summary">{row.summary}</span>
	</button>
	{#if open}
		<dl class="detail">
			<dt>Session</dt>
			<dd>{row.session_id}</dd>
			{#if row.decision !== null}<dt>Outcome</dt><dd>{row.decision}</dd>{/if}
			{#if row.approver !== null}<dt>Allowed by</dt><dd>{row.approver}</dd>{/if}
			{#if row.tool_call_id !== null}<dt>Tool call</dt><dd>{row.tool_call_id}</dd>{/if}
			{#each details as [name, value] (name)}
				<dt>{name}</dt>
				<dd>{value}</dd>
			{/each}
			<dt>Recorded in</dt>
			<dd>{row.source}, row {row.id}</dd>
		</dl>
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

	.summary {
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
		min-width: 0;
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
