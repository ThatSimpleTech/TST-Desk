<script lang="ts">
	// The files of one group in the restore dialog (TD-5585): a row for each,
	// or a folder to open where the project has thousands. Files that others
	// changed too have a tick each, and a folder of them has one for all.
	import type { RestoreFileEntry } from '../protocol';
	import { byFolder, fileNote } from '../restore-groups';

	interface Props {
		files: RestoreFileEntry[];
		/** Show the project's folders, each to be opened. */
		folded: boolean;
		ticks: boolean;
		ticked: ReadonlySet<string>;
		ontick: (paths: string[], on: boolean) => void;
		titleOf: (id: string) => string | null;
	}

	let { files, folded, ticks, ticked, ontick, titleOf }: Props = $props();

	/** A folder's rows come in parts: thousands at once would hold up the window. */
	const PART = 200;

	let shown: Record<string, number> = $state({});

	const folders = $derived(folded ? byFolder(files) : []);

	function count(n: number): string {
		return n === 1 ? '1 file' : `${n} files`;
	}
</script>

{#snippet row(file: RestoreFileEntry)}
	<li
		class="file"
		data-part="restore-file row"
		class:file--hand={ticks}
		data-state={file.lost != null ? 'lost' : ticks ? 'by-hand' : undefined}
	>
		{#if ticks}
			<label class="tick" data-part="restore-tick check-label">
				<input
					data-part="checkbox"
					type="checkbox"
					checked={ticked.has(file.path)}
					onchange={(event) => ontick([file.path], event.currentTarget.checked)}
				/>
				<span class="path" data-part="restore-path">{file.path}</span>
			</label>
		{:else}
			<span class="path" data-part="restore-path">{file.path}</span>
		{/if}
		<span class="note" data-part="restore-note">{fileNote(file, titleOf)}</span>
	</li>
{/snippet}

{#if folded}
	<ul class="files" data-part="restore-files list">
		{#each folders as folder (folder.name)}
			{@const inside = folder.files.map((file) => file.path)}
			{@const on = inside.filter((path) => ticked.has(path)).length}
			{@const open = shown[folder.name] ?? 0}
			<li class="folder" data-part="restore-folder">
				<div class="file" data-part="restore-file row">
					{#if ticks}
						<input
							data-part="checkbox"
							type="checkbox"
							aria-label="All of {folder.name || 'the files at the top'}"
							checked={on === inside.length}
							indeterminate={on > 0 && on < inside.length}
							onchange={(event) => ontick(inside, event.currentTarget.checked)}
						/>
					{/if}
					<button
						class="open"
						data-part="restore-folder-open button"
						type="button"
						aria-expanded={open > 0}
						onclick={() => (shown[folder.name] = open > 0 ? 0 : PART)}
						><span class="path" data-part="restore-path">{folder.name ? `${folder.name}/` : 'At the top'}</span>
						<span class="note" data-part="restore-note">{count(folder.files.length)}</span></button
					>
				</div>
				{#if open > 0}
					<ul class="files files--inside" data-part="restore-files list">
						{#each folder.files.slice(0, open) as file (file.path)}{@render row(file)}{/each}
					</ul>
					{#if folder.files.length > open}
						<button
							class="open files--inside"
							data-part="restore-folder-more button"
							type="button"
							onclick={() => (shown[folder.name] = open + PART)}>Show more ({folder.files.length - open} left)</button
						>
					{/if}
				{/if}
			</li>
		{/each}
	</ul>
{:else}
	<ul class="files" data-part="restore-files list">
		{#each files as file (file.path)}{@render row(file)}{/each}
	</ul>
{/if}

<style>
	.files {
		list-style: none;
		margin: 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
	}

	.files--inside {
		margin-left: var(--space-4);
	}

	.file {
		display: flex;
		flex-wrap: wrap;
		align-items: baseline;
		column-gap: var(--space-2);
	}

	.file--hand .path {
		color: var(--color-warn);
	}

	.tick {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
	}

	.path {
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		color: var(--color-ink);
		word-break: break-all;
	}

	.note {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		line-height: 1.5;
	}

	.open {
		padding: 0;
		border: none;
		background: none;
		color: var(--color-ink-secondary);
		font: inherit;
		font-size: var(--text-xs);
		text-align: left;
		cursor: pointer;
	}

	.open:hover {
		text-decoration: underline;
	}
</style>
