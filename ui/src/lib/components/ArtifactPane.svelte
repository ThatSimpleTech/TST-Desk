<script lang="ts">
	// Artifacts rail surface (TD-3202).
	//
	// Flat list of the bound session's artifacts. Click opens a preview —
	// markdown, highlighted code (the chat stack, not Monaco), or HTML in
	// a network-blocked sandbox. Copy is the source. Open in editor is
	// only a workspace path. Not a file tree; no apply/reject.
	//
	// A file the agent sent (TD-5144) is a compact file card with its own
	// buttons: it never asks for open_artifact or a text preview.
	import { tick } from 'svelte';
	import EmptyState from './EmptyState.svelte';
	import Icon from './Icon.svelte';
	import FileCard from './chat/FileCard.svelte';
	import Markdown from './chat/Markdown.svelte';
	import {
		asFencedMarkdown,
		artifactsEmptyCopy,
		copyArtifactSource,
		HTML_PREVIEW_SANDBOX,
		openArtifactInEditor,
		workspaceOpenPath,
	} from '../artifacts';
	import { artifactPreviewSrcdoc, STATIC_PREVIEW_NOTE } from '../artifact-html';
	import { artifacts, closeArtifact, selectArtifact } from '../artifacts.svelte.js';
	import { look } from '../looks/store.svelte.js';
	import { machineNameFor } from '../machines.svelte.js';
	import { staysOnCopy } from '../machines';
	import { sentFileFromEvent, type SentFileRef } from '../sent-files';
	import type { ArtifactEntry } from '../protocol';

	function sentFile(row: ArtifactEntry): SentFileRef | null {
		return artifacts.sessionId === null ? null : sentFileFromEvent(row, artifacts.sessionId);
	}

	// Another computer's artifacts stay there (TD-5015).
	let remoteName = $derived(machineNameFor(artifacts.sessionId));
	let empty = $derived(
		remoteName !== null ? staysOnCopy(remoteName) : artifactsEmptyCopy(artifacts.sessionId !== null),
	);
	let preview = $derived(artifacts.preview);
	let canOpen = $derived(
		preview !== null &&
			workspaceOpenPath(artifacts.workspacePath, preview.path, preview.artifactId) !== null,
	);

	// The list and the preview need room to stand beside each other. Where there
	// is none, every look but Classic shows one of them at a time (TD-5567): the
	// list first, the preview with a way back. The size decides, in the styles.
	let paged = $derived(look.current !== 'classic');
	let page = $derived(artifacts.selectedId === null ? 'list' : 'preview');
	let pane = $state<HTMLElement | null>(null);
	async function openRow(id: string): Promise<void> {
		selectArtifact(id);
		await tick();
		const back = pane?.querySelector<HTMLElement>('[data-page-turn]');
		if (back != null && back.getClientRects().length > 0) back.focus();
	}
	async function backToList(): Promise<void> {
		const at = artifacts.items.findIndex((row) => row.artifact_id === artifacts.selectedId);
		closeArtifact();
		await tick();
		pane?.querySelector<HTMLElement>(`[data-row="${at}"]`)?.focus();
	}

	function sandboxFrame(node: HTMLIFrameElement): void {
		// Empty sandbox must stay on the element. Svelte can drop an empty
		// string attribute; a missing sandbox is an unsandboxed iframe.
		node.setAttribute('sandbox', HTML_PREVIEW_SANDBOX);
	}

	async function copySource(): Promise<void> {
		if (preview?.source == null) return;
		await copyArtifactSource(preview.source);
	}

	async function openInOs(): Promise<void> {
		if (preview === null || remoteName !== null) return;
		await openArtifactInEditor(artifacts.workspacePath, preview.path, preview.artifactId);
	}
</script>

<div class="pane" data-part="artifacts-pane" data-page={paged ? page : undefined} bind:this={pane}>
	<section class="list-col" data-part="artifacts-list-col" aria-label="Artifacts">
		<h1 class="title" data-part="artifacts-title title">Artifacts</h1>
		<p class="lede" data-part="artifacts-lede hint">Files and outputs produced in this chat.</p>
		{#if artifacts.items.length === 0}
			<EmptyState align="start" body={empty} />
		{:else}
			<ul class="list" data-part="artifacts-list list">
				{#each artifacts.items as row, at (row.artifact_id)}
					{@const file = sentFile(row)}
					<li>
						{#if file !== null}
							<FileCard {file} compact />
						{:else}
							<button
								class="card"
								data-part="artifacts-card row-button"
								class:card-current={artifacts.selectedId === row.artifact_id}
								data-state={artifacts.selectedId === row.artifact_id ? 'active' : undefined}
								type="button"
								data-row={paged ? at : undefined}
								onclick={() => (paged ? void openRow(row.artifact_id) : selectArtifact(row.artifact_id))}
							>
								<span class="card-name" data-part="artifacts-card-name">{row.title}</span>
								<span class="card-meta" data-part="artifacts-card-meta">{row.mime}</span>
							</button>
						{/if}
					</li>
				{/each}
			</ul>
		{/if}
	</section>
	<section class="preview-col" data-part="artifacts-preview-col" aria-label="Artifact preview">
		{#if paged}
			<button class="action turn" data-part="artifacts-action page-back button" data-page-turn type="button" onclick={() => void backToList()}>
				<Icon name="chevron-left" size={14} />
				All artifacts
			</button>
		{/if}
		{#if preview === null}
			<EmptyState
				compact
				align="start"
				body={artifacts.loading ? 'Opening…' : 'Select an artifact to preview.'}
			/>
		{:else}
			<header class="preview-head" data-part="artifacts-preview-head">
				<h2 class="preview-title" data-part="artifacts-preview-title">{preview.title}</h2>
				<div class="actions" data-part="artifacts-actions actions">
					<button
						class="action"
						data-part="artifacts-action button"
						type="button"
						disabled={preview.source === null}
						onclick={() => void copySource()}
					>
						Copy source
					</button>
					{#if canOpen}
						<button class="action" data-part="artifacts-action button" type="button" onclick={() => void openInOs()}>
							Open in editor
						</button>
					{/if}
				</div>
			</header>
			{#if preview.caption}
				<p class="caption" data-part="artifacts-caption hint">{preview.caption}</p>
			{/if}
			{#if artifacts.error !== null}
				<p class="error" data-part="artifacts-error error">{artifacts.error}</p>
			{:else if preview.source === null}
				<EmptyState compact align="start" body="Opening…" />
			{:else if preview.kind === 'html'}
				<p class="static-note" data-part="artifacts-static-note">{STATIC_PREVIEW_NOTE}</p>
				<iframe
					class="html-frame"
					data-part="artifacts-html-frame"
					title={preview.title}
					sandbox={HTML_PREVIEW_SANDBOX}
					srcdoc={artifactPreviewSrcdoc(preview.source)}
					use:sandboxFrame
				></iframe>
			{:else if preview.kind === 'markdown'}
				<div class="md" data-part="artifacts-md"><Markdown text={preview.source} /></div>
			{:else}
				<div class="md" data-part="artifacts-md"><Markdown text={asFencedMarkdown(preview.source, preview.name ?? preview.path)} /></div>
			{/if}
		{/if}
	</section>
</div>

<style>
	.pane {
		display: flex;
		height: 100%;
		min-height: 0;
		background: var(--color-ground);
	}

	.list-col,
	.preview-col {
		min-width: 0;
		min-height: 0;
		overflow: auto;
	}

	.turn {
		display: none;
	}

	/* One column at a time where two do not fit. Only a pane with pages turns. */
	.pane[data-page] {
		container: columns / inline-size;
	}

	@container columns (max-width: 559px) {
		.turn {
			display: inline-flex;
			align-items: center;
			align-self: flex-start;
			gap: var(--space-1);
			margin-bottom: var(--space-4);
		}

		[data-page='list'] > .preview-col,
		[data-page='preview'] > .list-col {
			display: none;
		}

		[data-page] > .list-col,
		[data-page] > .preview-col {
			flex: 1 1 auto;
			border: 0;
		}
	}

	.list-col {
		flex: 0 0 18rem;
		padding: var(--space-8) var(--space-6);
		border-right: var(--border-width) solid var(--color-hairline);
	}

	.preview-col {
		flex: 1;
		padding: var(--space-8) var(--space-6);
		display: flex;
		flex-direction: column;
	}

	.title {
		margin: 0;
		font-family: var(--font-display);
		font-size: var(--text-3xl);
		font-weight: var(--weight-title);
		letter-spacing: var(--tracking-display);
		line-height: var(--leading-tight);
		color: var(--color-ink);
	}

	.lede {
		margin: var(--space-3) 0 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.error {
		margin: var(--space-4) 0 0;
		font-size: var(--text-sm);
		color: var(--color-err);
	}

	.list {
		list-style: none;
		margin: var(--space-6) 0 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.card {
		display: flex;
		flex-direction: column;
		gap: 1px;
		width: 100%;
		text-align: left;
		border: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
		border-radius: var(--radius-md);
		padding: var(--space-3) var(--space-4);
		cursor: pointer;
		color: var(--color-ink);
	}

	.card:hover,
	.card-current {
		background: var(--color-sunken);
	}

	.card-name {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
	}

	.card-meta {
		font-size: var(--text-xs);
		font-family: var(--font-mono);
		color: var(--color-ink-secondary);
	}

	.preview-head {
		display: flex;
		align-items: flex-start;
		justify-content: space-between;
		gap: var(--space-4);
	}

	.caption {
		margin: 0 0 var(--space-2);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.preview-title {
		margin: 0;
		font-family: var(--font-display);
		font-size: var(--text-xl);
		font-weight: var(--weight-display);
		letter-spacing: var(--tracking-display);
		color: var(--color-ink);
	}

	.actions {
		display: flex;
		gap: var(--space-2);
		flex-shrink: 0;
	}

	.action {
		border: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
		color: var(--color-ink);
		border-radius: var(--radius-md);
		padding: var(--space-1) var(--space-3);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		cursor: pointer;
	}

	.action:hover:not(:disabled) {
		background: var(--color-sunken);
	}

	.action:disabled {
		color: var(--color-ink-muted);
		cursor: default;
	}

	.md {
		margin-top: var(--space-6);
		min-height: 0;
	}

	.static-note {
		margin: 0;
		padding: var(--space-1) var(--space-3);
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	.html-frame {
		flex: 1;
		width: 100%;
		min-height: 16rem;
		margin-top: var(--space-6);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-lifted);
	}
</style>
