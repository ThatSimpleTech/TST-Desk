<script lang="ts">
	// Project list and project home (TD-2801).
	//
	// Rail Projects lands here instead of the title-bar recents menu.
	// Selecting a row shows a home: folder name, New chat (`new_session`
	// in that workspace), and recents filtered to that path. Columns
	// Context is a later story. Memory is the project-home column (TD-2601),
	// not a rail row.
	import EmptyState from './EmptyState.svelte';
	import Icon from './Icon.svelte';
	import OpenFolderButton from './OpenFolderButton.svelte';
	import { isTauri } from '../open-file';
	import { workspaceName } from '../session-status.svelte.js';
	import { workspaces } from '../workspaces.svelte.js';
	import {
		projects,
		selectProject,
		showHome,
		showProjects,
	} from '../projects.svelte.js';
	import {
		firstFolderCopy,
		pinnedProjects,
		projectListEmptyCopy,
		projectRecentsEmptyCopy,
		projectSessions,
		unpinnedRecents,
	} from '../projects';
	import { setWorkspacePin } from '../workspaces.svelte.js';
	import {
		activityTone,
		liveActivity,
		liveWord,
		newSessionInWorkspace,
		recencyLabel,
		rowTitle,
		rowTitleFull,
		selectRow,
		sessions,
	} from '../sessions.svelte.js';
	import { toggleArchivedView } from '../session-actions.svelte.js';
	import { archivedToggle } from '../rail';
	import { isBridged } from '../bridged-id';
	import InstructionsColumn from './InstructionsColumn.svelte';
	import MemoryColumn from './MemoryColumn.svelte';
	import ContextColumn from './ContextColumn.svelte';
	import CharterColumn from './CharterColumn.svelte';
	import { look } from '../looks/store.svelte.js';

	// The choice of a folder is the desktop app's own dialog.
	const onComputer = isTauri();
	let known = $derived(workspaces.entries);
	let pinned = $derived(pinnedProjects(workspaces.entries, workspaces.pinned));
	let recentsList = $derived(unpinnedRecents(workspaces.entries, workspaces.pinned));
	let selected = $derived(projects.selectedPath);
	// A project is a folder on this computer: its recents are this
	// computer's own sessions, even when another computer (or a self-pair)
	// has a folder at the same path (TD-5015).
	let ownRows = $derived(sessions.rows.filter((r) => !isBridged(r.sessionId)));
	let recents = $derived(
		selected === null
			? []
			: projectSessions(ownRows, selected, { archived: sessions.showArchived }),
	);
	let shelf = $derived(archivedToggle(sessions.showArchived));

	function openRecent(sessionId: string): void {
		selectRow(sessionId);
		showHome();
	}
</script>

<!-- Modern (TD-5567) has the chats first, as the wide column; the others last. -->
{#snippet chats()}
	<section class="col" data-part="projects-column" aria-label="Recents">
		<div class="recents-head" data-part="projects-recents-head">
			<h2 class="section" data-part="projects-section section-label">{sessions.showArchived ? 'Archived' : 'Recents'}</h2>
			<button
				class="shelf"
				data-part="projects-shelf link-button"
				type="button"
				aria-pressed={sessions.showArchived}
				aria-label={shelf.hint}
				title={shelf.hint}
				onclick={() => toggleArchivedView()}
			>
				{shelf.label}
			</button>
		</div>
		{#if recents.length === 0}
			<EmptyState align="start" body={projectRecentsEmptyCopy(sessions.showArchived)} />
		{:else}
			<ul class="list" data-part="projects-list list">
				{#each recents as row (row.sessionId)}
					<li>
						<button class="card" data-part="projects-card row-button" type="button" onclick={() => openRecent(row.sessionId)}>
							<span
								class="dot dot-{activityTone(liveActivity(row))}"
								data-part="projects-dot dot"
								class:dot-live={liveActivity(row) === 'working'}
								data-state={liveActivity(row)}
								aria-hidden="true"
							></span>
							<span class="card-text" data-part="projects-card-text">
								<span class="card-name" data-part="projects-card-name" title={rowTitleFull(row)}>{look.current === 'classic' ? rowTitle(row) : rowTitleFull(row)}</span>
								<span class="card-path" data-part="projects-card-path"
									>{liveWord(row)} · {recencyLabel(row.updatedAt)}</span
								>
							</span>
						</button>
					</li>
				{/each}
			</ul>
		{/if}
	</section>
{/snippet}

<div class="pane" data-part="projects-pane">
	<div class="column" data-part="projects-column">
		{#if selected === null}
			<h1 class="title" data-part="projects-title title">Projects</h1>
			<p class="lede" data-part="projects-lede hint">Workspaces you've opened.</p>
			{#if known.length === 0 && pinned.length === 0}
				{#if look.current === 'classic'}
					<EmptyState align="start" body={projectListEmptyCopy()} />
				{:else}
					<EmptyState align="start" body={firstFolderCopy('projects', onComputer)}>
						{#if onComputer}<OpenFolderButton />{/if}
					</EmptyState>
				{/if}
			{:else}
				{#if pinned.length > 0}
					<h2 class="section" data-part="projects-section section-label">Pinned</h2>
					<ul class="list" data-part="projects-list list">
						{#each pinned as entry (entry.path)}
							<li class="row" data-part="projects-row row">
								<button
									class="card"
									data-part="projects-card row-button"
									type="button"
									onclick={() => selectProject(entry.path)}
								>
									<span class="card-icon" data-part="projects-card-icon" aria-hidden="true"><Icon name="folder" size={16} /></span>
									<span class="card-text" data-part="projects-card-text">
										<span class="card-name" data-part="projects-card-name">{workspaceName(entry.path)}</span>
										<span class="card-path" data-part="projects-card-path">{entry.path}</span>
									</span>
								</button>
								<button
									class="pin pin--on"
									data-part="projects-pin icon-button"
									type="button"
									aria-label="Unpin project"
									onclick={() => setWorkspacePin(entry.path, false)}
								>Unpin</button>
							</li>
						{/each}
					</ul>
				{/if}
				<h2 class="section recents-label" data-part="projects-section section-label">Recents</h2>
				{#if recentsList.length > 0}
					<ul class="list" data-part="projects-list list">
						{#each recentsList as entry (entry.path)}
							<li class="row" data-part="projects-row row">
								<button
									class="card"
									data-part="projects-card row-button"
									type="button"
									onclick={() => selectProject(entry.path)}
								>
									<span class="card-icon" data-part="projects-card-icon" aria-hidden="true"><Icon name="folder" size={16} /></span>
									<span class="card-text" data-part="projects-card-text">
										<span class="card-name" data-part="projects-card-name">{workspaceName(entry.path)}</span>
										<span class="card-path" data-part="projects-card-path">{entry.path}</span>
									</span>
								</button>
								<button
									class="pin"
									data-part="projects-pin icon-button"
									type="button"
									aria-label="Pin project"
									onclick={() => setWorkspacePin(entry.path, true)}
								>Pin</button>
							</li>
						{/each}
					</ul>
				{/if}
			{/if}
		{:else}
			<button class="back" data-part="projects-back link-button" type="button" onclick={() => showProjects()}>
				<Icon name="chevron-left" size={14} />
				All projects
			</button>
			<div class="home-head" data-part="projects-home-head">
				<div class="home-id" data-part="projects-home-id">
					<h1 class="title" data-part="projects-title title">{workspaceName(selected)}</h1>
					<p class="path" data-part="projects-path">{selected}</p>
				</div>
				<button
					class="new-chat"
					data-part="projects-new-chat button button-primary"
					type="button"
					onclick={() => {
						if (selected !== null) newSessionInWorkspace(selected);
					}}
				>
					<Icon name="plus" size={14} />
					New chat
				</button>
			</div>
			<div class="home-cols" data-part="projects-home-cols">
				{#if look.current === 'modern'}{@render chats()}{/if}
				<InstructionsColumn workspacePath={selected} />
				<MemoryColumn workspacePath={selected} />
				<ContextColumn workspacePath={selected} />
				<CharterColumn workspacePath={selected} />
				{#if look.current !== 'modern'}{@render chats()}{/if}
			</div>
		{/if}
	</div>
</div>

<style>
	.pane {
		display: flex;
		flex-direction: column;
		height: 100%;
		min-height: 0;
		background: var(--color-ground);
	}

	.column {
		flex: 1;
		min-height: 0;
		overflow-y: auto;
		width: min(760px, 100%);
		margin-inline: auto;
		padding: var(--space-8) var(--space-6) var(--space-10);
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

	.list {
		list-style: none;
		margin: var(--space-3) 0 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.row {
		display: flex;
		align-items: center;
		gap: var(--space-2);
	}

	.pin {
		flex-shrink: 0;
		border: none;
		background: transparent;
		color: var(--color-link);
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		cursor: pointer;
		padding: var(--space-1);
	}

	.recents-label {
		margin-top: var(--space-6);
	}

	.card {
		display: flex;
		align-items: center;
		gap: var(--space-3);
		width: 100%;
		min-width: 0;
		text-align: left;
		border: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
		border-radius: var(--radius-md);
		padding: var(--space-3) var(--space-4);
		cursor: pointer;
		color: var(--color-ink);
	}

	.card:hover {
		background: var(--color-sunken);
	}

	.card-icon {
		display: inline-flex;
		color: var(--color-ink-secondary);
		flex-shrink: 0;
	}

	.card-text {
		display: flex;
		flex-direction: column;
		gap: 1px;
		min-width: 0;
	}

	.card-name {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
	}

	.card-path {
		font-size: var(--text-xs);
		font-family: var(--font-mono);
		color: var(--color-ink-secondary);
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.back {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		margin: 0 0 var(--space-4);
		padding: 0;
		border: none;
		background: transparent;
		color: var(--color-ink-secondary);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		cursor: pointer;
	}

	.back:hover {
		color: var(--color-ink);
	}

	.home-head {
		display: flex;
		align-items: flex-start;
		justify-content: space-between;
		gap: var(--space-4);
	}

	.home-id {
		min-width: 0;
	}

	.path {
		margin: var(--space-2) 0 0;
		font-size: var(--text-xs);
		font-family: var(--font-mono);
		color: var(--color-ink-secondary);
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.new-chat {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		flex-shrink: 0;
		border: none;
		background: var(--color-primary);
		color: var(--color-on-primary);
		border-radius: var(--radius-md);
		padding: var(--space-2) var(--space-3);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		cursor: pointer;
	}

	.new-chat:hover {
		background: var(--color-primary-hover);
	}

	.home-cols {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-8);
		margin-top: var(--space-8);
	}

	.col {
		flex: 1 1 16rem;
		min-width: 0;
	}

	.recents-head {
		display: flex;
		align-items: baseline;
		justify-content: space-between;
		gap: var(--space-2);
	}

	.section {
		margin: 0;
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		letter-spacing: var(--label-tracking);
		text-transform: var(--label-case);
		color: var(--color-ink-muted);
	}

	.shelf {
		border: none;
		background: transparent;
		color: var(--color-link);
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		cursor: pointer;
		padding: 0;
	}

	.dot {
		width: var(--dot-size);
		height: var(--dot-size);
		border-radius: var(--radius-dot);
		flex-shrink: 0;
	}

	.dot-info {
		background: var(--color-live);
	}
	.dot-warning {
		background: var(--color-warn);
	}
	.dot-danger {
		background: var(--color-err);
	}
	.dot-success {
		background: var(--color-ok);
	}
	.dot-muted {
		background: var(--color-ink-muted);
	}

	.dot-live {
		animation: dot-pulse 1.4s ease-in-out infinite;
	}

	@keyframes dot-pulse {
		0%,
		100% {
			opacity: 1;
		}
		50% {
			opacity: 0.4;
		}
	}

	@media (prefers-reduced-motion: reduce) {
		.dot-live {
			animation: none;
		}
	}
</style>
