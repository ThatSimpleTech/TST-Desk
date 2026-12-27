<script lang="ts">
	// Folder trust card (SECUX2-01). A project's own AGENTS.md or CLAUDE.md,
	// .tst/rules, skills, workers, memory and commands load only once the
	// person trusts the folder. Trust is given to the text shown here: a file
	// changed by anything but the person's own edits in TST Desk (a git pull,
	// another editor, the agent's own writes) asks again (audit of 0.5.10).
	// TD-5529: it asks in one line above the message box; Review opens the
	// files. A file with characters that show as nothing opens them itself.
	import AskMark from './AskMark.svelte';
	import { decideFolderTrust, followingRemoteSession, session } from '../session-status.svelte.js';
	import { hasInvisible, markedParts, previewOf } from '../trust-preview';
	import RetroSign from './RetroSign.svelte';

	const KIND_LABELS: Record<string, string> = {
		instructions: 'Instructions',
		rules: 'Rule',
		skills: 'Skill',
		workers: 'Worker',
		memory: 'Memory',
		commands: 'Command'
	};
	let expanded: Record<string, boolean> = $state({});

	const trust = $derived(session.folderTrust);
	const remote = $derived(followingRemoteSession());
	const added = $derived((trust?.trusted_kinds?.length ?? 0) > 0);
	// Use the local raw text for this computer's window when available.
	function localFor(path: string, sha256: string | undefined) {
		const found = session.folderTrustLocal?.[path];
		return found && (!sha256 || found.sha256 === sha256) ? found : undefined;
	}
	let reviewing = $state(false);
	$effect(() => {
		void session.folderTrust;
		reviewing = false;
		expanded = {};
	});
	const hidden = $derived(
		trust?.state === 'pending' &&
			trust.files.some((file) => hasInvisible(localFor(file.path, file.sha256)?.text ?? file.text ?? ''))
	);
	const names = $derived.by(() => {
		if (trust === null || trust.files.length === 0) return 'Project instructions';
		const more = trust.files.length - 1 + (trust.more ?? 0);
		return trust.files[0].path + (more > 0 ? ` and ${more} more` : '');
	});
</script>

{#if trust !== null}
	<section class="trust-bar" data-part="trust-bar bar" aria-label="Project instructions trust" data-toasts-above>
		{#if reviewing || hidden}
			<article class="card" data-part="trust-card card" aria-label="Load this project's instructions?">
				<RetroSign name="warn" />
				<header class="card-head" data-part="trust-card-head card-head">
					<AskMark icon="folder" />
					<span class="card-title" data-part="trust-card-title card-title title"
						>{added ? 'New instructions in this project' : "Load this project's instructions?"}</span
					>
					<span class="badge" data-part="trust-badge badge">{trust.files.length} file{trust.files.length === 1 ? '' : 's'}</span>
					{#if reviewing}
						<button class="btn btn--link" data-part="trust-button link-button" type="button" onclick={() => (reviewing = false)}>Hide</button>
					{/if}
				</header>
				<p class="lede" data-part="trust-lede hint">
					Trust this folder to load its project instructions and settings.
				</p>
				<ul class="rules" data-part="trust-rules list">
					{#each trust.files as file (file.path)}
						<li class="rule" data-part="trust-rule row">
							<span class="rule-key" data-part="trust-rule-key">{KIND_LABELS[file.kind] ?? file.kind}</span>
							<code>{file.path}</code>
							{#if file.changed}<span class="badge" data-part="trust-badge badge">Changed</span>{/if}
						</li>
						{#if file.text}
							{@const local = localFor(file.path, file.sha256)}
							{@const preview = previewOf(local?.text ?? file.text, expanded[file.path] === true)}
							{@const parts = markedParts(preview.shown, local?.marks)}
							{@const hasInvisible = parts.some((p) => p.invisible)}
							<li class="file-text" data-part="trust-file-text row">
								<details class="preview-fold" data-part="trust-preview-fold fold" open={hasInvisible}>
									<summary data-part="fold-summary">Preview {file.path}</summary>
									<pre aria-label={`Text of ${file.path}`}>{#each parts as part, i (i)}{#if part.invisible}<span
													class="invisible"
													data-part="trust-invisible"
													title="A character that shows as nothing; the agent reads it">{part.text}</span
												>{:else if part.local}<mark
													class="local"
													data-part="trust-local"
													title="Shown only on this computer">{part.text}</mark
												>{:else}{part.text}{/if}{/each}</pre>
									{#if (local?.marks?.length ?? 0) > 0}
										<span class="lede local-note" data-part="trust-lede hint"
											>Marked values are shown only on this computer.</span
										>
									{/if}
									{#if preview.hidden > 0}
										<button class="btn btn--link" data-part="trust-button link-button" type="button" onclick={() => (expanded[file.path] = true)}
											>Show all ({preview.hidden} more line{preview.hidden === 1 ? '' : 's'})</button
										>
									{/if}
								</details>
							</li>
						{/if}
					{/each}
				</ul>
				{#if (trust.more ?? 0) > 0}
					<p class="lede" data-part="trust-lede hint">
						+{trust.more} more file{trust.more === 1 ? '' : 's'} in this folder.
					</p>
				{/if}
				{#if remote}
					<p class="lede" data-part="trust-lede hint">Decide on the computer this session runs on.</p>
				{:else}
					<footer class="card-actions" data-part="trust-card-actions card-actions actions">
						<button class="btn btn--accept" data-part="trust-accept button button-primary" type="button" onclick={() => decideFolderTrust(true)}
							>Trust this folder</button
						>
						<button class="btn btn--reject" data-part="trust-reject button" type="button" onclick={() => decideFolderTrust(false)}
							>Run without them</button
						>
					</footer>
				{/if}
			</article>
		{:else}
			<div class="notice" data-part="trust-notice notice">
				<span class="names" data-part="trust-names" title={trust.files.map((file) => file.path).join('\n')}
					>{added ? 'New instructions in this project: ' : ''}{names} not loaded</span
				>
				<span class="notice-actions" data-part="trust-notice-actions actions">
					{#if trust.state === 'pending' && !remote}
						<button class="btn btn--accept" data-part="trust-accept button button-primary" type="button" onclick={() => decideFolderTrust(true)}>Trust</button>
						<button class="btn btn--reject" data-part="trust-reject button" type="button" onclick={() => decideFolderTrust(false)}
							>Run without</button
						>
					{/if}
					<button class="btn btn--link" data-part="trust-button link-button" type="button" onclick={() => (reviewing = true)}>Review</button>
				</span>
			</div>
		{/if}
	</section>
{/if}

<style>
	.invisible {
		color: var(--color-warn);
		font-weight: 600;
	}
	.preview-fold summary {
		cursor: pointer;
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		padding: var(--space-1) 0;
		list-style: revert;
	}
	.preview-fold summary:hover {
		color: var(--color-ink);
	}
	.file-text pre {
		margin: var(--space-1) 0 0;
		padding: var(--space-2) var(--space-3);
		max-height: calc(var(--space-12) * 6);
		overflow: auto;
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		white-space: pre-wrap;
		color: var(--color-ink);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
	}
	.trust-bar {
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
		margin: 0 var(--space-4) var(--space-2);
		max-height: 40%;
		overflow-y: auto;
		flex-shrink: 0;
	}
	.card {
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
		padding: var(--space-4);
		background: var(--color-ground);
		border: var(--border-width) solid var(--color-hairline);
		border-left: var(--space-1) solid var(--color-warn);
		border-radius: var(--radius-md);
		box-shadow: var(--shadow-sm);
	}
	.card-head {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
	}
	.card-title {
		font-size: var(--text-sm);
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
	}
	.badge {
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		padding: var(--space-1) var(--space-2);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-pill);
		color: var(--color-ink-secondary);
		flex-shrink: 0;
	}
	.lede {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		line-height: var(--leading-normal);
	}
	.rules {
		margin: 0;
		padding: 0;
		list-style: none;
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}
	.rule {
		display: grid;
		grid-template-columns: minmax(0, 1fr) minmax(0, 2fr) minmax(0, 1fr);
		gap: var(--space-2);
		padding: var(--space-2) var(--space-3);
		background: var(--color-sunken);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		font-size: var(--text-xs);
	}
	.rule-key {
		font-weight: var(--weight-semibold);
	}
	.notice {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-1) var(--space-3);
		padding: var(--space-1) var(--space-2) var(--space-1) var(--space-3);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
	}
	.names {
		flex: 1 1 12rem;
		min-width: 0;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.notice-actions {
		display: flex;
		align-items: center;
		gap: var(--space-1);
	}
	.notice .btn {
		padding: var(--space-1) var(--space-3);
	}
	.card-actions {
		display: flex;
		justify-content: flex-end;
		gap: var(--space-2);
	}
	.btn {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		padding: var(--space-2) var(--space-4);
		border: var(--border-width) solid transparent;
		border-radius: var(--radius-md);
		cursor: pointer;
	}
	.btn--accept {
		background: var(--color-primary);
		color: var(--color-on-primary);
	}
	.btn--reject {
		background: transparent;
		color: var(--color-ink);
		border-color: var(--color-hairline);
	}
	.btn--link {
		background: transparent;
		color: var(--color-link);
		padding: var(--space-1) var(--space-2);
	}
	mark.local {
		background: color-mix(in srgb, var(--color-warn) 22%, transparent);
		color: inherit;
		border-radius: var(--radius-sm);
	}
</style>
