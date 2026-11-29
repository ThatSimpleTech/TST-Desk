<script lang="ts">
	// Folder trust card (SECUX2-01). A project's own AGENTS.md or CLAUDE.md,
	// .tst/rules, skills, workers, memory and commands load only once the
	// person trusts the folder. Trust is given to the text shown here: a file
	// changed by anything but the person's own edits in TST Desk (a git pull,
	// another editor, the agent's own writes) asks again (audit of 0.5.10).
	import { decideFolderTrust, followingRemoteSession, session } from '../session-status.svelte.js';
	import { markedParts, previewOf } from '../trust-preview';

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
	// Trust is given only to text this window was shown in full: the
	// computer's own window gets each file's raw text, in memory only. A
	// phone or another viewer gets the redacted card and decides nothing here
	// (audit of 0.5.12).
	// The local text this window holds for *file*, when it is the bytes the
	// card hashed.
	function localFor(path: string, sha256: string | undefined) {
		const found = session.folderTrustLocal?.[path];
		return found && sha256 && found.sha256 === sha256 ? found : undefined;
	}
	const seenInFull = $derived(
		trust !== null &&
			trust.files.every((file) => !file.sha256 || localFor(file.path, file.sha256) !== undefined),
	);
	// Every line is on screen: no file waits behind "Show all" (review of
	// TD-5414: collapsed lines were trusted unseen).
	const allExpanded = $derived(
		trust !== null &&
			trust.files.every((file) => {
				const local = localFor(file.path, file.sha256);
				return !file.sha256 || previewOf(local?.text ?? '', expanded[file.path] === true).hidden === 0;
			}),
	);
	// This window has the card's text, but a file changed between the reads.
	const changedUnderneath = $derived(session.folderTrustLocal !== null && !seenInFull);
	let reviewing = $state(false);
	$effect(() => {
		void session.folderTrust;
		reviewing = false;
		expanded = {};
	});
</script>

{#if trust !== null}
	<footer class="trust-bar" aria-label="Project instructions trust">
		{#if trust.state === 'pending' || reviewing}
			<article class="card" aria-label="Load this project's instructions?">
				<header class="card-head">
					<span class="card-title"
						>{added ? 'New instructions in this project' : "Load this project's instructions?"}</span
					>
					<span class="badge">{trust.files.length} file{trust.files.length === 1 ? '' : 's'}</span>
				</header>
				<p class="lede">
					This folder has its own instructions for the agent. They go into every prompt and can
					steer what it does, so they load only once you trust the folder. Until then this chat
					runs without them. You trust the text shown here: if a file changes by anything but
					your own edits in TST Desk, the agent's included, this asks again.
				</p>
				<ul class="rules">
					{#each trust.files as file (file.path)}
						<li class="rule">
							<span class="rule-key">{KIND_LABELS[file.kind] ?? file.kind}</span>
							<code>{file.path}</code>
							{#if file.changed}<span class="badge">Changed since you trusted it</span>{/if}
						</li>
						{#if file.text}
							{@const local = localFor(file.path, file.sha256)}
							{@const preview = previewOf(local?.text ?? file.text, expanded[file.path] === true)}
							{@const parts = markedParts(preview.shown, local?.marks)}
							<li class="file-text">
								<pre aria-label={`Text of ${file.path}`}>{#each parts as part, i (i)}{#if part.invisible}<span
												class="invisible"
												title="A character that shows as nothing; the agent reads it">{part.text}</span
											>{:else if part.local}<mark
												class="local"
												title="Shown only on this computer">{part.text}</mark
											>{:else}{part.text}{/if}{/each}</pre>
								{#if (local?.marks?.length ?? 0) > 0}
									<span class="lede local-note"
										>Marked values are shown only on this computer: they are hidden from logs and
										from other devices.</span
									>
								{/if}
								{#if preview.hidden > 0}
									<button class="btn btn--link" type="button" onclick={() => (expanded[file.path] = true)}
										>Show all ({preview.hidden} more line{preview.hidden === 1 ? '' : 's'})</button
									>
								{/if}
								{#if file.truncated && preview.hidden === 0}
									<span class="lede"
										>This file is too long to show here, so trusting the folder does not cover it; split it into smaller files to load it.</span
									>
								{/if}
							</li>
						{/if}
					{/each}
				</ul>
				{#if (trust.more ?? 0) > 0}
					<p class="lede">
						{trust.more} more file{trust.more === 1 ? '' : 's'} not listed here; trusting covers only
						those shown, and the rest ask again.
					</p>
				{/if}
				{#if remote}
					<p class="lede">Decide on the computer this session runs on.</p>
				{:else if changedUnderneath}
					<p class="lede">A file changed while it was shown. Review it again when the card updates.</p>
				{:else if !seenInFull}
					<!-- Deciding is the computer's (decide_folder_trust is loopback-only). -->
					<p class="lede">Review on the computer to trust. Values that look like keys are hidden here.</p>
				{:else if !allExpanded}
					<p class="lede">Show all of each file to trust it: you trust every line.</p>
					<footer class="card-actions">
						<button class="btn btn--reject" type="button" onclick={() => decideFolderTrust(false)}
							>Run without them</button
						>
					</footer>
				{:else}
					<footer class="card-actions">
						<button class="btn btn--accept" type="button" onclick={() => decideFolderTrust(true)}
							>Trust this folder</button
						>
						<button class="btn btn--reject" type="button" onclick={() => decideFolderTrust(false)}
							>Run without them</button
						>
					</footer>
				{/if}
			</article>
		{:else}
			<div class="notice">
				<span>This project's own instructions are not loaded. You chose to run without them.</span>
				<button class="btn btn--link" type="button" onclick={() => (reviewing = true)}>Review</button>
			</div>
		{/if}
	</footer>
{/if}

<style>
	.invisible {
		color: var(--color-warn);
		font-weight: 600;
	}
	.file-text pre {
		margin: 0;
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
		padding: var(--space-3) var(--space-4);
		border-top: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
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
		border-radius: var(--radius-full);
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
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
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
		background: var(--color-accent);
		color: var(--color-on-accent);
	}
	.btn--reject {
		background: transparent;
		color: var(--color-ink);
		border-color: var(--color-hairline);
	}
	.btn--link {
		background: transparent;
		color: var(--color-accent);
		padding: var(--space-1) var(--space-2);
	}
	mark.local {
		background: color-mix(in srgb, var(--color-warn) 22%, transparent);
		color: inherit;
		border-radius: var(--radius-sm);
	}
</style>
