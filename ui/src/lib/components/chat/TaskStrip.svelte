<script lang="ts">
	// The native loop's task list above the composer (TD-5122). On a phone
	// the chat is the one pane on screen, so this is where the list shows
	// there; on a wide window the Plan pane has it as well. Until opened: how
	// far along, and the item in progress, under what is happening now while a
	// turn runs (TD-5522). It stays through the review of a finished list and
	// goes when the job has ended, whatever is left on it (TD-5607): the reply
	// says what that is, and the Plan pane still has the list.
	//
	// Modern on a phone says two things, a line each (TD-5567): what happens now
	// with the short count at its end, and the task. The long count, with what is
	// blocked and dropped, is on the screen once the strip is open, or where no
	// task is left to name; a screen reader has it always.
	import type { TaskListItem } from '../../protocol';
	import type { WorkStatus } from '../../work-status';
	import { look } from '../../looks/store.svelte.js';
	import { currentTask, progressCount, progressLabel, showTaskStrip } from '../../task-list';
	import Icon from '../Icon.svelte';
	import TaskListView from '../TaskListView.svelte';

	let {
		items,
		status = null,
		ended = false
	}: { items: readonly TaskListItem[]; status?: WorkStatus | null; ended?: boolean } = $props();

	let open = $state(false);
	let current = $derived(currentTask(items));
	let live = $derived(status?.live === true);
	const uid = $props.id();
	let summaryId = $derived(`task-strip-${uid}`);
</script>

{#if showTaskStrip(items, live, ended)}
	<section class="strip" data-part="tasks" aria-label="Task progress">
		<button
			class="head"
			data-part="tasks-head row-button"
			type="button"
			aria-label="Task list"
			aria-describedby={summaryId}
			aria-expanded={open}
			onclick={() => (open = !open)}
		>
			<span class="summary" data-part="tasks-summary" id={summaryId}>
				{#if live && status !== null}
					<span class="now" data-part="tasks-now" data-state={status.state} title={status.line}>{status.line}</span>
				{/if}
				{#if look.current === 'modern' && !open && current !== null}
					<span class="count" data-part="tasks-count" aria-hidden="true">{progressCount(items)}</span>
				{/if}
				<span class="list" data-part="tasks-list">
					<span class="progress" data-part="tasks-progress">Tasks · {progressLabel(items)}</span>
					{#if current !== null && !open}
						<span class="current" data-part="tasks-current">{current.content}</span>
					{/if}
				</span>
			</span>
			<span class="caret" data-part="tasks-caret" class:caret-open={open} data-state={open ? 'open' : undefined} aria-hidden="true">
				<Icon name="chevron-down" size={14} />
			</span>
		</button>
		{#if open}
			<div class="body" data-part="tasks-body">
				<TaskListView {items} />
			</div>
		{/if}
	</section>
{/if}

<style>
	.strip {
		margin: 0 var(--space-4) var(--space-2);
		background: var(--color-sunken);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-lg);
	}

	.head {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		width: 100%;
		padding: var(--space-1) var(--space-2) var(--space-1) var(--space-3);
		font: inherit;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: none;
		border-radius: var(--radius-lg);
		cursor: pointer;
		text-align: left;
	}

	.head:focus-visible {
		outline: var(--focus-ring);
		outline-offset: 1px;
	}

	.summary {
		display: flex;
		flex-direction: column;
		flex: 1;
		min-width: 0;
	}

	.list {
		display: flex;
		gap: var(--space-2);
		min-width: 0;
	}

	.now {
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
		font-weight: var(--weight-medium);
		color: var(--color-ink);
	}

	.now[data-state='waiting'] {
		color: var(--color-warn);
	}

	.progress {
		flex: none;
		color: var(--color-ink-muted);
	}

	/* Only where a look has no room for the long one (looks/modern-chat.css). */
	.count {
		display: none;
	}

	.current {
		min-width: 0;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
		color: var(--color-ink);
	}

	.caret {
		display: inline-flex;
		flex: none;
		color: var(--color-ink-muted);
		transition: transform var(--transition-fast);
	}

	.caret-open {
		transform: rotate(180deg);
	}

	.body {
		max-height: calc(var(--space-16) * 3);
		overflow-y: auto;
		padding: 0 var(--space-3) var(--space-2);
	}

	/* A phone on its side: one line, so the chat above keeps the other. */
	@media (pointer: coarse) and (max-device-height: 499px) {
		.summary {
			flex-direction: row;
			gap: var(--space-3);
		}

		.now {
			max-width: 50%;
		}
	}
</style>
