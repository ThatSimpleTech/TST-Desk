<script lang="ts">
	// One todo-loop step on the reply it belongs to (TD-5459): a muted line,
	// so the window shows why the agent kept going or stopped.
	import type { TodoNote } from '../../chat-message';
	import { todoLabel } from '../../todo-loop';

	let { note }: { note: TodoNote } = $props();
</script>

<p class="todo-note" data-kind={note.kind} role="note">{todoLabel(note)}</p>

<style>
	.todo-note {
		margin: var(--space-1) 0;
		font-size: var(--text-sm);
		color: var(--color-ink-muted);
	}
	.todo-note[data-kind='paused'] {
		color: var(--color-ink);
	}
</style>
