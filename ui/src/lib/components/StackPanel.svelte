<script lang="ts">
	// Resolved instruction-stack panel (TD-1201).
	//
	// Presentational view over stack-store: sources arrive in precedence
	// order from the daemon, per-file token counts and total come from the
	// same payload, and the cache badge reports the provider-reported state
	// (never inferred here — "unknown until a turn runs" and "provider
	// reports no cache figure" are both real answers, and neither is a
	// miss).
	// The loop pushes a fresh stack when steering changes at a turn
	// boundary (TD-509). Subscribe and refresh live in AppShell
	// (TD-1204) — this panel is only in the DOM on the Stack tab, so
	// owning the subscriber here dropped every reply that arrived
	// while the user was on Activity, and raced refresh ahead of
	// subscribe on first open. Clicking a file opens it in the system
	// editor via tauri-plugin-opener.
	import EmptyState from './EmptyState.svelte';
	import { stack } from '../stack-store.svelte.js';
	import {
		cacheBadge,
		cacheLabel,
		formatTokens,
		memoryPlaceholderCopy,
		memoryReasonLabel,
		skillIgnoredBadge,
		skillIgnoredTitle,
		warningBadge,
	} from '../stack-store';
	import { openSessionPath } from '../open-file';
	import { session } from '../session-status.svelte.js';
	import Icon from './Icon.svelte';
	import { states } from '../looks/parts';

	const badge = $derived(cacheBadge(stack.lastCachedTokens, stack.cacheObserved));

	// Another computer's stack names files on that computer (TD-5015).
	function open(path: string): void {
		void openSessionPath(session.sessionId, path);
	}

	function baseName(path: string): string {
		return path.split('/').pop() ?? path;
	}
</script>

<div class="stack-panel" data-part="stack">
	{#if !stack.loaded}
		<EmptyState icon="layers" body="No instruction stack yet." />
	{:else}
		<ul class="sources" data-part="stack-sources list">
			{#each stack.sources as entry (entry.path)}
				<li class="source" data-part="stack-source card" class:inactive={!entry.active} data-state={!entry.active ? 'inactive' : undefined}>
					<button class="file" data-part="stack-file row-button" onclick={() => open(entry.path)} title={entry.path}>
						<span class="name" data-part="stack-name">{baseName(entry.path)}</span>
						<span class="tokens" data-part="stack-tokens">{formatTokens(entry.tokens)} tok</span>
					</button>
					<div class="meta" data-part="stack-meta">
						<span class="precedence" data-part="stack-precedence">{entry.precedence}</span>
						{#if !entry.active}
							<span class="chip chip-off" data-part="stack-chip chip" data-state="off">not in prompt</span>
						{/if}
						{#if entry.applies_to}
							<!-- TD-503's touch-tracking is not plumbed yet (no caller
							     passes matched_paths), so scoped rules are always
							     loaded. Show prompt membership, not a match verdict;
							     'matched/unmatched' lands with the tracking. -->
							{#if entry.active}
								<span class="chip chip-on" data-part="stack-chip chip" data-state="on">in prompt</span>
							{/if}
							<span class="globs" data-part="stack-globs" title="appliesTo — path-scoped rule">{entry.applies_to.join(', ')}</span>
						{/if}
						{#if entry.subtree}
							<span class="scope" data-part="stack-scope">subtree {entry.subtree}</span>
						{/if}
						{#if entry.is_fallback}
							<span class="chip chip-note" data-part="stack-chip chip" data-state="note">CLAUDE.md fallback</span>
						{/if}
						{#if entry.shadowed_path}
							<span class="chip chip-note" data-part="stack-chip chip" data-state="note" title={entry.shadowed_path}>
								shadows {baseName(entry.shadowed_path)}
							</span>
						{/if}
						{#each entry.warnings as warning}
							<span class="chip chip-warn" data-part="stack-chip chip" data-state="warn" title={warning}
								><Icon name="alert" size={11} /> {warningBadge(warning)}</span
							>
						{/each}
					</div>
					{#if entry.imports && entry.imports.length > 0}
						<ul class="imports" data-part="stack-imports list">
							{#each entry.imports as imp (imp.path)}
								<li style={`--depth: ${imp.depth}`}>
									<button class="file import" data-part="stack-file row-button" onclick={() => open(imp.path)} title={imp.path}>
										<span class="name" data-part="stack-name">{baseName(imp.path)}</span>
									</button>
									{#if imp.issue}
										<span class="chip chip-warn" data-part="stack-chip chip" data-state="warn" title={imp.issue}
											><Icon name="alert" size={11} /> import issue</span
										>
									{/if}
								</li>
							{/each}
						</ul>
					{/if}
				</li>
			{/each}
		</ul>
		{#if stack.skills.length > 0}
			<section class="memory" data-part="stack-memory" aria-label="Skills">
				<h2 class="memory-head" data-part="stack-memory-head section-label">Skills</h2>
				<ul class="sources" data-part="stack-sources list">
					{#each stack.skills as skill (skill.name)}
						<li class="source" data-part="stack-source card" class:inactive={!skill.loaded} data-state={!skill.loaded ? 'inactive' : undefined}>
							<div class="file" data-part="stack-file">
								<span class="name" data-part="stack-name">{skill.name}</span>
								<span class="tokens" data-part="stack-tokens">{formatTokens(skill.tokens)} tok</span>
							</div>
							<div class="meta" data-part="stack-meta">
								<span class="precedence" data-part="stack-precedence">{skill.source}</span>
								{#if skill.loaded}
									<span class="chip chip-on" data-part="stack-chip chip" data-state="on">loaded</span>
								{:else if skill.user_only}
									<span class="chip chip-off" data-part="stack-chip chip" data-state="off" title="disable-model-invocation: only /{skill.name} loads it"
										>slash only</span
									>
								{:else}
									<span class="chip chip-off" data-part="stack-chip chip" data-state="off">catalog</span>
								{/if}
								{#if skillIgnoredBadge(skill.ignored_keys)}
									<span class="chip chip-warn" data-part="stack-chip chip" data-state="warn" title={skillIgnoredTitle(skill.ignored_keys ?? [])}
										><Icon name="alert" size={11} /> {skillIgnoredBadge(skill.ignored_keys)}</span
									>
								{/if}
								{#if skill.description}
									<span class="globs" data-part="stack-globs">{skill.description}</span>
								{/if}
							</div>
						</li>
					{/each}
				</ul>
			</section>
		{/if}
		<section class="memory" data-part="stack-memory" aria-label="Memory">
			<h2 class="memory-head" data-part="stack-memory-head section-label">Memory</h2>
			{#if stack.memoryPlaceholder && stack.memory.length === 0}
				<p class="memory-empty" data-part="stack-memory-empty">{memoryPlaceholderCopy()}</p>
			{:else}
				<ul class="sources" data-part="stack-sources list">
					{#each stack.memory as entry (entry.path)}
						<li class="source" data-part="stack-source card">
							<button class="file" data-part="stack-file row-button" onclick={() => open(entry.path)} title={entry.path}>
								<span class="name" data-part="stack-name">{baseName(entry.path)}</span>
								<span class="tokens" data-part="stack-tokens">{formatTokens(entry.tokens)} tok</span>
							</button>
							<div class="meta" data-part="stack-meta">
								<span class="chip chip-note" data-part="stack-chip chip" data-state="note">{memoryReasonLabel(entry.reason)}</span>
							</div>
						</li>
					{/each}
				</ul>
			{/if}
			{#if stack.memoryDropped.length > 0}
				<h3 class="memory-head" data-part="stack-memory-head section-label">Dropped</h3>
				<ul class="sources" data-part="stack-sources list">
					{#each stack.memoryDropped as entry (entry.path)}
						<li class="source inactive" data-part="stack-source card" data-state="inactive">
							<button class="file" data-part="stack-file row-button" onclick={() => open(entry.path)} title={entry.path}>
								<span class="name" data-part="stack-name">{baseName(entry.path)}</span>
								<span class="tokens" data-part="stack-tokens">{formatTokens(entry.tokens)} tok</span>
							</button>
							<div class="meta" data-part="stack-meta">
								<span class="chip chip-off" data-part="stack-chip chip" data-state="off">{memoryReasonLabel(entry.reason)}</span>
								<span class="chip chip-off" data-part="stack-chip chip" data-state="off">budget</span>
							</div>
						</li>
					{/each}
				</ul>
			{/if}
		</section>
		<footer class="totals" data-part="stack-totals">
			<span class="total" data-part="stack-total">{formatTokens(stack.totalTokens)} tokens ({stack.tokenMethod})</span>
			<span
				class="cache"
				data-part="stack-cache"
				class:cache-hit={badge === 'hit'}
				class:cache-miss={badge === 'miss'}
				data-state={states({ hit: badge === 'hit', miss: badge === 'miss' })}
			>
				{cacheLabel(stack.lastCachedTokens, stack.cacheObserved, stack.lastPromptTokens)}
			</span>
		</footer>
	{/if}
</div>

<style>
	.stack-panel {
		height: 100%;
		overflow-y: auto;
		display: flex;
		flex-direction: column;
	}

	.sources {
		flex: 1;
		list-style: none;
		margin: 0;
		padding: var(--space-2) 0;
	}

	.source {
		padding: var(--space-2) var(--space-4);
		border-bottom: var(--border-width) solid var(--color-hairline);
	}

	.source.inactive {
		opacity: 0.6;
	}

	.file {
		display: flex;
		justify-content: space-between;
		align-items: baseline;
		gap: var(--space-3);
		width: 100%;
		padding: 0;
		border: none;
		background: none;
		color: var(--color-ink);
		font-size: var(--text-sm);
		font-weight: var(--weight-semibold);
		cursor: pointer;
		text-align: left;
	}

	.file:hover .name {
		text-decoration: underline;
	}

	.file .tokens {
		color: var(--color-ink-muted);
		font-weight: var(--weight-normal);
		white-space: nowrap;
	}

	.meta {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: var(--space-2);
		margin-top: var(--space-1);
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	.chip {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		padding: 0 var(--space-2);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		white-space: nowrap;
	}

	.chip-on {
		color: var(--color-ok);
		border-color: var(--color-ok);
	}

	.chip-off {
		color: var(--color-ink-muted);
	}

	.chip-warn {
		color: var(--color-warn);
		border-color: var(--color-warn);
	}

	.chip-note {
		color: var(--color-accent);
		border-color: var(--color-accent);
	}

	.imports {
		list-style: none;
		margin: var(--space-1) 0 0;
		padding: 0;
	}

	.imports li {
		display: flex;
		align-items: baseline;
		gap: var(--space-2);
		/* Imports arrive flattened with their nesting depth — re-nest
		   visually under the importer. */
		padding-left: calc(var(--depth, 1) * var(--space-4));
	}

	.file.import {
		font-weight: var(--weight-normal);
		color: var(--color-ink-muted);
		width: auto;
	}

	.memory {
		border-top: var(--border-width) solid var(--color-hairline);
	}

	.memory-head {
		margin: 0;
		padding: var(--space-3) var(--space-4) 0;
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		letter-spacing: var(--label-tracking);
		text-transform: var(--label-case);
		color: var(--color-ink-muted);
	}

	.memory-empty {
		padding: var(--space-2) var(--space-4) var(--space-3);
		margin: 0;
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	.totals {
		display: flex;
		justify-content: space-between;
		align-items: baseline;
		gap: var(--space-3);
		padding: var(--space-3) var(--space-4);
		border-top: var(--border-width) solid var(--color-hairline);
		font-size: var(--text-sm);
		position: sticky;
		bottom: 0;
		background: var(--color-lifted);
	}

	.cache {
		color: var(--color-ink-muted);
	}

	.cache-hit {
		color: var(--color-ok);
	}

	.cache-miss {
		color: var(--color-warn);
	}
</style>
