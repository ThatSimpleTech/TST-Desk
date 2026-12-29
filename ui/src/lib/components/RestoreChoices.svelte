<script lang="ts">
	// What a restore would do (TD-5585): the files by whose change they are,
	// those that others changed too unticked, a tick for each repository's own
	// state, and what the undo doesn't know.
	import { machineOf, rawId } from '../bridged-id';
	import { chat } from '../chat-store.svelte.js';
	import { rowTitle } from '../rail-activity';
	import { FOLDERS_ABOVE, gitLabel, notCovered, restoreGroups } from '../restore-groups';
	import { rewind, tick, tickGit } from '../rewind-store.svelte.js';
	import { sessions } from '../sessions.svelte.js';
	import type { FilesRestorePreview } from '../protocol';
	import RestoreFileList from './RestoreFileList.svelte';

	let { preview }: { preview: FilesRestorePreview } = $props();

	const groups = $derived(restoreGroups(preview));
	const folded = $derived(preview.files.length > FOLDERS_ABOVE);
	const ticked = $derived(new Set(rewind.ticked));
	const repositories = $derived(preview.git_state ?? []);
	const unknown = $derived(notCovered(preview.not_covered ?? []));

	/** The engine names other chats by their id on its own computer. */
	function titleOf(id: string): string | null {
		const machine = machineOf(chat.sessionId);
		const row = sessions.rows.find((r) => rawId(r.sessionId) === id && machineOf(r.sessionId) === machine);
		return row === undefined ? null : rowTitle(row);
	}
</script>

{#each groups as group (group.id)}
	<section class="group" data-part="restore-group" data-state={group.id} aria-label={group.title}>
		<h3 class="sub" data-part="restore-sub title">{group.title}</h3>
		{#if group.note !== null}
			<p class="warn" data-part="restore-warn notice" role="note">{group.note}</p>
		{/if}
		<RestoreFileList files={group.files} {folded} ticks={group.ticks} {ticked} ontick={tick} {titleOf} />
	</section>
{/each}

{#each repositories as state (state.folder ?? '')}
	<label class="tick" data-part="restore-git check-label">
		<input
			data-part="checkbox"
			type="checkbox"
			checked={rewind.gitTicked.includes(state.folder ?? '')}
			onchange={() => tickGit(state.folder ?? '')}
		/>
		<span>{gitLabel(state)}</span>
	</label>
{/each}

{#each unknown as line (line)}
	<p class="note" data-part="restore-unknown notice" role="note">{line}</p>
{/each}

<style>
	.group {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
	}

	.sub {
		margin: 0;
		font-size: var(--text-sm);
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
	}

	.warn,
	.note {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		line-height: 1.5;
		overflow-wrap: anywhere;
	}

	.warn {
		color: var(--color-warn);
	}

	.tick {
		display: flex;
		align-items: baseline;
		gap: var(--space-2);
		font-size: var(--text-sm);
		color: var(--color-ink);
	}
</style>
