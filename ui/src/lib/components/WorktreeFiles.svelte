<script lang="ts">
	// The files in a chat's worktree that are in no commit, each with a tick
	// (TD-5581). Merge back commits the ticked ones only: a stray file, such as
	// one with a key in it, is seen before it is in the project's history.
	import { sessions } from '../sessions.svelte.js';
</script>

<p class="copy" data-part="rail-row-copy">In no commit yet. Merge back commits the ticked files:</p>
<ul class="files" data-part="rail-row-files list" aria-label="Files to commit">
	{#each sessions.worktreeFiles as file (file.name)}
		<li>
			<label class="file" data-part="rail-row-file check-label" title={file.name}>
				<input data-part="checkbox" type="checkbox" bind:checked={file.take} />
				<span class="name" data-part="rail-row-file-name">{file.name}</span>
			</label>
		</li>
	{/each}
</ul>
{#if sessions.worktreeFiles.some((file) => !file.take)}
	<p class="copy" data-part="rail-row-copy">What you leave out stays in the worktree’s folder, which is then kept.</p>
{/if}

<style>
	.copy {
		margin: 0;
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		line-height: var(--leading-normal);
		color: var(--color-ink-secondary);
	}

	.files {
		list-style: none;
		margin: 0;
		padding: 0;
		max-height: calc(var(--space-8) * 5);
		overflow-y: auto;
	}

	.file {
		display: flex;
		align-items: flex-start;
		gap: var(--space-1);
		cursor: pointer;
	}

	.name {
		min-width: 0;
		overflow-wrap: anywhere;
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		line-height: var(--leading-normal);
		color: var(--color-ink);
	}
</style>
