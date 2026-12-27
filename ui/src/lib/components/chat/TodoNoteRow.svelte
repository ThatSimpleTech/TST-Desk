<script lang="ts">
	// One todo-loop step (TD-5459), or the agent's answer about a step, an
	// item or the whole work against its goal (TD-5466), on the reply it
	// belongs to: a muted line, so the window shows why the agent kept going,
	// undid or stopped.
	import type { GoalNote, TodoNote } from '../../chat-message';
	import { goalLabel, todoLabel } from '../../todo-loop';

	let { note = null, goal = null }: { note?: TodoNote | null; goal?: GoalNote | null } = $props();

	const text = $derived(note !== null ? todoLabel(note) : goal !== null ? goalLabel(goal) : '');
	const kind = $derived(
		note !== null ? (note.byApp ? 'goal-by-app' : note.kind) : goal !== null ? `goal-${goal.answer}` : ''
	);
</script>

{#if text !== ''}
	<p class="todo-note" data-part="todo-note" data-kind={kind} role="note">{text}</p>
{/if}

<style>
	.todo-note {
		margin: var(--space-1) 0;
		font-size: var(--text-sm);
		color: var(--color-ink-muted);
	}
	/* A stronger model's advice comes in lines of its own. */
	.todo-note[data-kind='advice_given'] {
		white-space: pre-wrap;
	}
	.todo-note[data-kind='paused'],
	.todo-note[data-kind='goal_changed'],
	.todo-note[data-kind='goal-by-app'],
	.todo-note[data-kind='goal-not_closer'],
	.todo-note[data-kind='goal-needs_user'] {
		color: var(--color-ink);
	}
</style>
