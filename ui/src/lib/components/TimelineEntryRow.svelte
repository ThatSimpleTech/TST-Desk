<script lang="ts">
	// Presentational timeline row: a collapsed one-liner (kind glyph, kind
	// label, title, preview) that expands to full details — arguments, output,
	// a syntax-highlighted diff for file writes, and the live shell stream.
	// All visual decisions come from entry-view.ts (AC #6); this stays a view.
	import Icon from './Icon.svelte';
	import { reveal } from '../reveal';
	import DiffPreview from './DiffPreview.svelte';
	import type { TimelineEntry } from '../timeline';
	import type { WorkerStep } from '../protocol';
	import { formatWorkerTranscript } from '../worker-transcript';
	import { KIND_LABELS, entryIcon, entryTone, isQuietEntry, isScalarDetail } from '../entry-view';
	import { workerLabel, type WorkerFold } from '../timeline-view';
	import { states } from '../looks/parts';
	import { openUndo } from '../rewind-store.svelte.js';

	interface Props {
		entry: TimelineEntry;
		expanded: boolean;
		ontoggle: () => void;
		/** TD-5423: drawn under its delegate or workflow row, indented. */
		nested?: boolean;
		/** TD-5423: a delegate or workflow row's children, and their toggle. */
		workers?: WorkerFold | null;
		onworkers?: () => void;
	}

	let { entry, expanded, ontoggle, nested = false, workers = null, onworkers }: Props = $props();

	let tone = $derived(entryTone(entry));
	let icon = $derived(entryIcon(entry));
	let kindLabel = $derived(KIND_LABELS[entry.kind]);
	let quiet = $derived(isQuietEntry(entry));

	let diff = $derived(typeof entry.details.diff === 'string' ? (entry.details.diff as string) : null);
	// A delegate's worker steps (TD-5117), set only when the daemon sent some.
	let transcript = $derived(
		Array.isArray(entry.details.transcript)
			? formatWorkerTranscript(entry.details.transcript as WorkerStep[])
			: null
	);

	// Output, diff, transcript and name have their own places in the row;
	// the rest is a key/value grid — scalars inline, structures in a code block.
	let fields = $derived(
		Object.entries(entry.details).filter(
			([key]) => key !== 'output' && key !== 'diff' && key !== 'name' && key !== 'transcript'
		)
	);

	// A restore of files can be taken back (TD-5585), also where the chat no longer shows its line.
	let undoable = $derived(entry.kind === 'restore' && typeof entry.details.undo_point === 'number');

	function undoRestore(): void {
		const { turn_id, git_state } = entry.details as { turn_id: string; git_state?: string[] };
		openUndo(turn_id, { seq: entry.seq, gitState: git_state ?? [] });
	}

	function pretty(value: unknown): string {
		if (typeof value === 'string') return reveal(value);
		return reveal(JSON.stringify(value, null, 2));
	}

	function inline(value: string | number | boolean | null): string {
		return value === null ? '—' : reveal(String(value));
	}
</script>

<div class="row row--{tone}" data-part="activity-entry" class:row--quiet={quiet} class:row--nested={nested} class:expanded data-state={states({ [tone]: true, quiet, nested, open: expanded })}>
	<div class="row-line" data-part="activity-entry-line">
		<button class="row-main" data-part="activity-entry-open row-button" type="button" onclick={ontoggle} aria-expanded={expanded}>
			<span class="glyph" data-part="activity-entry-glyph" aria-hidden="true"><Icon name={icon} size={14} /></span>
			<span class="kind" data-part="activity-entry-kind">{kindLabel}</span>
			{#if entry.title.trim().toLowerCase() !== (kindLabel ?? '').trim().toLowerCase()}
				<span class="title" data-part="activity-entry-title title">{reveal(entry.title)}</span>
			{/if}
			<span class="preview" data-part="activity-entry-preview">{reveal(entry.preview)}</span>
			{#if entry.progress}<span class="progress" data-part="activity-entry-progress" aria-live="polite">{entry.progress}</span>{/if}
			<span class="chevron" data-part="activity-entry-chevron" class:chevron--open={expanded} data-state={expanded ? 'open' : undefined} aria-hidden="true">
				<Icon name="chevron-right" size={14} />
			</span>
		</button>
		{#if workers && workers.rows > 0}
			<button
				class="workers"
				data-part="activity-entry-workers button"
				type="button"
				aria-expanded={workers.open}
				title={workers.open ? 'Hide what the workers did' : 'Show what the workers did'}
				onclick={onworkers}
			>
				<span class="chevron" data-part="activity-entry-chevron" class:chevron--open={workers.open} data-state={workers.open ? 'open' : undefined} aria-hidden="true">
					<Icon name="chevron-right" size={12} />
				</span>
				{workerLabel(workers)}
			</button>
		{/if}
	</div>

	{#if expanded}
		<div class="details" data-part="activity-entry-details">
			{#if undoable}
				<button class="undo" data-part="activity-entry-undo button" type="button" onclick={undoRestore}>Undo this restore</button>
			{/if}
			{#if entry.stdout || entry.stderr}
				<section class="section" data-part="activity-entry-section">
					<h4 class="section-title" data-part="activity-entry-section-title title">Streaming output</h4>
					{#if entry.stdout}<pre class="code" data-part="activity-entry-code code">{entry.stdout}</pre>{/if}
					{#if entry.stderr}<pre class="code code--stderr" data-part="activity-entry-code code" data-state="stderr">{entry.stderr}</pre>{/if}
				</section>
			{/if}

			{#if entry.details.output}
				<section class="section" data-part="activity-entry-section">
					<h4 class="section-title" data-part="activity-entry-section-title title">Output</h4>
					<pre class="code" data-part="activity-entry-code code">{entry.details.output as string}</pre>
				</section>
			{/if}

			{#if diff}
				<section class="section" data-part="activity-entry-section">
					<h4 class="section-title" data-part="activity-entry-section-title title">Diff</h4>
					<DiffPreview {diff} />
				</section>
			{/if}

			{#if transcript}
				<section class="section" data-part="activity-entry-section">
					<h4 class="section-title" data-part="activity-entry-section-title title">Worker transcript</h4>
					<pre class="code" data-part="activity-entry-code code">{transcript}</pre>
				</section>
			{/if}

			{#if fields.length > 0}
				<dl class="fields" data-part="activity-entry-fields pairs">
					{#each fields as [key, value] (key)}
						<dt class="field-key" data-part="activity-entry-field-key">{key}</dt>
						{#if isScalarDetail(value)}
							<dd class="field-value field-value--inline" data-part="activity-entry-field-value">{inline(value)}</dd>
						{:else}
							<dd class="field-value" data-part="activity-entry-field-value"><pre class="code" data-part="activity-entry-code code">{pretty(value)}</pre></dd>
						{/if}
					{/each}
				</dl>
			{/if}
		</div>
	{/if}
</div>

<style>
	.row {
		/* Collapsed height must equal ActivityTimeline's ROW_HEIGHT (32px).
		   border-box (global) includes the border, so the total stays exact. */
		height: 32px;
		border-bottom: var(--border-width) solid var(--color-hairline);
		background: var(--color-ground);
	}

	.row.expanded {
		height: auto;
	}

	/* The row's line: the row itself, and a delegate or workflow row's
	   worker toggle beside it (TD-5423). */
	.row-line {
		display: flex;
		align-items: stretch;
		height: 100%;
	}

	.row.expanded .row-line {
		height: auto;
	}

	.row-main {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		flex: 1 1 auto;
		min-width: 0;
		width: 100%;
		height: 100%;
		padding: 0 var(--space-3);
		border: none;
		background: transparent;
		color: var(--color-ink);
		font-size: var(--text-xs);
		cursor: pointer;
		text-align: left;
		/* A quiet row's narrow layout asks how wide the row is (TD-5150). */
		container-type: inline-size;
	}

	.row-main:hover {
		background: var(--color-sunken);
	}

	/* A worker's row sits a step in from its delegate or workflow row. */
	.row--nested .row-main {
		padding-left: calc(var(--space-3) + var(--space-4));
	}

	.row--nested {
		box-shadow: inset var(--border-width) 0 0 var(--color-hairline);
	}

	.undo {
		align-self: flex-start;
		padding: var(--space-1) var(--space-2);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: transparent;
		color: var(--color-ink);
		font-size: var(--text-xs);
		cursor: pointer;
	}

	.workers {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		flex-shrink: 0;
		padding: 0 var(--space-3);
		border: none;
		border-left: var(--border-width) solid var(--color-hairline);
		background: transparent;
		color: var(--color-ink-secondary);
		font-size: var(--text-xs);
		white-space: nowrap;
		cursor: pointer;
	}

	.workers:hover {
		color: var(--color-ink);
		background: var(--color-sunken);
	}

	.workers:focus-visible {
		outline-offset: -2px;
	}

	/* Keep the ring inside the 32px row; the virtual list clips outside it. */
	.row-main:focus-visible {
		outline-offset: -2px;
	}

	/* One glyph per entry kind, coloured by outcome (AC #6): the shape says
	   what happened, the colour says how it went. */
	.glyph {
		display: inline-flex;
		flex-shrink: 0;
		color: var(--color-ink-muted);
	}

	.row--info .glyph { color: var(--color-live-ink); }
	.row--success .glyph { color: var(--color-ok); }
	.row--warning .glyph { color: var(--color-warn); }
	.row--danger .glyph { color: var(--color-err); }

	.kind {
		color: var(--color-ink-secondary);
		font-weight: var(--weight-semibold);
		text-transform: var(--label-case);
		letter-spacing: var(--label-tracking);
		flex-shrink: 0;
	}

	.title {
		font-weight: var(--weight-medium);
		font-family: var(--font-mono);
		flex-shrink: 0;
		max-width: 40%;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.preview {
		color: var(--color-ink-secondary);
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
		flex: 1;
	}

	/* Bookkeeping rows (a tool-output trim, TD-5150) step back: muted words,
	   regular weight, so a compaction still stands out among them. Their
	   title is the numbers ("3 results · 1.2k tokens freed"), set in the
	   UI face, not mono, so it is short. It takes its full width before the
	   preview gets any (the preview's basis is 0), and when the row cannot
	   hold it the tail is cut, never the numbers at its start. Measured in
	   e2e/trim-row.spec.ts at the phone's 200px pane and the desktop's 320px. */
	.row--quiet .kind,
	.row--quiet .title,
	.row--quiet .preview {
		color: var(--color-ink-muted);
		font-weight: var(--weight-normal);
	}

	.row--quiet .title {
		font-family: var(--font-sans);
		max-width: none;
		flex: 0 1 auto;
		min-width: 0;
	}

	/* Below 360px (the phone's 200px pane, the desktop's default 320px)
	   the preview would be a stub like "Trimm…": it goes, and its gap goes
	   to the title. Wider panes show "Trimmed tool output · before → after". */
	@container (max-width: 359px) {
		.row--quiet .preview {
			display: none;
		}
	}

	.progress {
		color: var(--color-ink-secondary);
		font-variant-numeric: tabular-nums;
		white-space: nowrap;
		flex: none;
	}

	.chevron {
		display: inline-flex;
		color: var(--color-ink-muted);
		flex-shrink: 0;
		transition: transform var(--dur-exit) var(--ease-out);
	}

	.chevron--open {
		transform: rotate(90deg);
	}

	.details {
		padding: var(--space-3);
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
		background: var(--color-sunken);
		animation: rise var(--dur-enter) var(--ease-out);
	}

	.section {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.section-title {
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		color: var(--color-ink-secondary);
		margin: 0;
	}

	.code {
		margin: 0;
		padding: var(--space-2) var(--space-3);
		background: var(--color-ground);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		line-height: var(--leading-normal);
		white-space: pre-wrap;
		word-break: break-word;
		overflow-x: auto;
	}

	.code--stderr {
		color: var(--color-err);
	}

	/* The diff itself is DiffPreview, shared with the Files and Work panes
	   (AC #3) so one write looks the same wherever it is opened. */

	/* Key/value grid: keys in their own column so a dozen fields read as a
	   table, not a stack of labelled boxes. */
	.fields {
		margin: 0;
		display: grid;
		grid-template-columns: max-content minmax(0, 1fr);
		gap: var(--space-1) var(--space-3);
		align-items: baseline;
	}

	.field-key {
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		color: var(--color-ink-secondary);
	}

	.field-value {
		margin: 0;
		min-width: 0;
	}

	.field-value--inline {
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		color: var(--color-ink);
		white-space: pre-wrap;
		word-break: break-word;
	}
</style>
