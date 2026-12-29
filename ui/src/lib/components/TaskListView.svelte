<script lang="ts">
	// The native loop's task list as the daemon sent it (TD-5122): one row
	// per item, its state as a word and a mark, so it reads without colour.
	// Shared by the Plan pane and the chat's task strip. What a blocked step asks
	// of the person stands above its name (TD-5607).
	import type { TaskListItem } from '../protocol';
	import { itemWord } from '../task-list';

	/** ended: the job is over, so no step is being worked on. */
	let { items, ended = false }: { items: readonly TaskListItem[]; ended?: boolean } = $props();
</script>

<ol class="tasks" data-part="task-list list" aria-label="Tasks">
	{#each items as item, i (i)}
		<li class="task" data-part="task row" data-status={item.status} data-state={item.status}>
			<span class="mark" data-part="task-mark" aria-hidden="true"
				>{item.status === 'done'
					? '✓'
					: item.status === 'in_progress' && !ended
						? '▸'
						: item.status === 'blocked'
							? '⊘'
							: item.status === 'dropped'
								? '–'
								: '○'}</span
			>
			<span class="body" data-part="task-body">
				<span class="content" data-part="task-content">{item.ask || item.waits_for || item.content}</span>
				{#if item.ask || item.waits_for}<span class="detail" data-part="task-detail">{item.content}</span>{/if}
				{#if item.check}<span class="detail check" data-part="task-detail">Check: {item.check}</span>{/if}
				{#if item.note}<span class="detail note" data-part="task-detail"
						>{item.status === 'dropped' ? 'Dropped: ' : ''}{item.note}</span
					>{/if}
			</span>
			<span class="status" data-part="task-status">{itemWord(item, ended)}</span>
		</li>
	{/each}
</ol>

<style>
	.tasks {
		list-style: none;
		margin: 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		font-size: var(--text-sm);
	}
	.task {
		display: flex;
		align-items: baseline;
		gap: var(--space-2);
		min-width: 0;
	}
	.mark {
		flex: none;
		width: 1em;
		text-align: center;
		color: var(--color-ink-muted);
	}
	.task[data-status='in_progress'] .mark {
		color: var(--color-live-ink);
	}
	.body {
		flex: 1;
		min-width: 0;
		display: flex;
		flex-direction: column;
	}
	.content {
		min-width: 0;
		overflow-wrap: anywhere;
	}
	.detail {
		font-size: 0.75rem;
		color: var(--color-ink-muted);
		overflow-wrap: anywhere;
	}
	.task:is([data-status='done'], [data-status='dropped']) .content {
		color: var(--color-ink-muted);
		text-decoration: line-through;
	}
	.task[data-status='in_progress'] .content {
		font-weight: 600;
	}
	.status {
		flex: none;
		color: var(--color-ink-muted);
		font-size: 0.75rem;
		text-transform: var(--label-case);
	}
</style>
