<script lang="ts">
	import { autofocus } from '../modal';
	// One session row and its lifecycle affordances (TD-1715).
	//
	// Split out of SessionRail so the rail stays a list and this file owns the
	// row's three states: at rest (attach on click), menu open (Archive, Move,
	// Delete), and one of the two committed steps — Delete's confirm or Move's
	// project picker. Only one row can be in a non-rest state at a time; the
	// store enforces that, not this markup.
	//
	// Nothing here decides whether Delete or Move will be *allowed*. The daemon
	// alone knows if a turn is in flight, so both are always offered and its
	// refusal renders in place, under the row that asked.
	import Icon from './Icon.svelte';
	import {
		CLOSE_WORKTREE_HINTS,
		DELETE_CONFIRM,
		DELETE_WORKTREE_NOTE,
		rowActions,
		type RailRowActionId
	} from '../rail';
	import { workspaceName } from '../session-status.svelte.js';
	import {
		closeRowMenus,
		ACTIVITY_LABELS,
		liveActivity,
		liveWord,
		ROW_STATE_LABELS,
		rowSubtitle,
		rowHit,
		rowTitleFull,
		sessions,
		activityTone,
		type SessionRow
	} from '../sessions.svelte.js';
	import { UNTITLED_CHAT } from '../rail-activity';
	import {
		cancelRename,
		closeWorktree,
		confirmDelete,
		moveRow,
		moveTargets,
		openSessionInNewWindow,
		renameSession,
		requestDelete,
		requestMove,
		requestCloseWorktree,
		requestRename,
		scheduleThisChat,
		setArchived,
		setStarred,
		toggleRowMenu
	} from '../session-actions.svelte.js';

	// TD-5015: `remote` marks a session another computer runs (no Move or
	// Schedule here); `offline` greys it while that computer is unreachable,
	// in the muted ink token rather than opacity so it stays AA.
	let {
		row,
		active,
		onselect,
		remote = false,
		offline = false
	}: {
		row: SessionRow;
		active: boolean;
		onselect: () => void;
		remote?: boolean;
		offline?: boolean;
	} = $props();

	let menuOpen = $derived(sessions.menuFor === row.sessionId);
	let confirming = $derived(sessions.confirmDeleteFor === row.sessionId);
	let moving = $derived(sessions.moveFor === row.sessionId);
	let renaming = $derived(sessions.renameFor === row.sessionId);
	let closingTree = $derived(sessions.closeWorktreeFor === row.sessionId);
	let activity = $derived(liveActivity(row));
	// TD-5129: the message the search box found in this session, if any.
	let hit = $derived(rowHit(row));
	let targets = $derived(moving ? moveTargets(row.sessionId) : []);
	let draft = $state('');
	let inputEl = $state<HTMLInputElement | undefined>(undefined);
	let renameSeed = $state<string | null>(null);

	// Only surface a state word when the session is active, waiting, or abnormal;
	// quiet finished sessions let the dot speak without repeating "Done" on every row.
	const QUIET_STATES: ReadonlySet<string> = new Set(['none', 'idle', 'complete', 'running']);
	let statusWord = $derived(
		activity !== 'finished'
			? ACTIVITY_LABELS[activity]
			: QUIET_STATES.has(row.state)
				? null
				: ROW_STATE_LABELS[row.state]
	);
	let tooltip = $derived(
		`${rowTitleFull(row)}\n${row.sessionId.slice(0, 8)} · ${rowSubtitle(row)} · ${statusWord ?? liveWord(row)}`
	);

	$effect(() => {
		if (!renaming) {
			renameSeed = null;
			return;
		}
		if (renameSeed === row.sessionId) return;
		// Empty for a chat without a name: leaving the box saves what is in it.
		draft = row.title ?? '';
		renameSeed = row.sessionId;
	});

	$effect(() => {
		if (renaming && inputEl !== undefined) {
			inputEl.focus();
			inputEl.select();
		}
	});

	function run(id: RailRowActionId): void {
		if (id === 'star') setStarred(row.sessionId, true);
		else if (id === 'unstar') setStarred(row.sessionId, false);
		else if (id === 'rename') requestRename(row.sessionId);
		else if (id === 'schedule') scheduleThisChat(row.sessionId);
		else if (id === 'archive') setArchived(row.sessionId, true);
		else if (id === 'unarchive') setArchived(row.sessionId, false);
		else if (id === 'move') requestMove(row.sessionId);
		else if (id === 'open-window') openSessionInNewWindow(row.sessionId);
		else if (id === 'close-worktree') requestCloseWorktree(row.sessionId);
		else if (id === 'delete') requestDelete(row.sessionId);
	}

	function commitRename(): void {
		if (sessions.renameFor !== row.sessionId) return;
		renameSession(row.sessionId, draft);
	}

	function onRenameKey(event: KeyboardEvent): void {
		if (event.key === 'Enter') {
			event.preventDefault();
			commitRename();
		} else if (event.key === 'Escape') {
			event.preventDefault();
			cancelRename();
		}
	}
</script>

<div class="wrap" class:wrap-open={menuOpen || confirming || moving || renaming || closingTree}>
	<div class="row" class:row-active={active}>
		<button
			class="open"
			class:open-offline={offline}
			type="button"
			data-rail-row={row.sessionId}
			aria-current={active ? 'true' : undefined}
			title={tooltip}
			onclick={onselect}
		>
			<span
				class="dot dot-{activityTone(activity)}"
				class:dot-live={activity === 'working'}
				aria-hidden="true"
			></span>
			<span class="row-text">
				<span class="row-title" title={rowTitleFull(row)}>{rowTitleFull(row)}</span>
				<span class="row-sub">
					<span class="row-where">{rowSubtitle(row)}</span>
					{#if statusWord !== null}· <span class="row-state">{statusWord}</span>{/if}
				</span>
				{#if hit !== null}
					<span class="row-hit" title={`Turn ${hit.turn}, ${hit.role === 'user' ? 'you' : 'the assistant'}: ${hit.snippet}`}>
						<span class="row-hit-who">{hit.role === 'user' ? 'You' : 'Reply'}:</span>
						{hit.snippet}
					</span>
				{/if}
				{#if row.worktree !== null}
					<!-- TD-5126: the branch this session's worktree is on. -->
					<span class="row-branch" title={`Works in a git worktree on ${row.worktree.branch}`}>
						<Icon name="branch" size={11} />
						<span class="row-branch-name">{row.worktree.branch}</span>
					</span>
				{/if}
			</span>
		</button>
		<button
			class="more"
			class:more-open={menuOpen}
			type="button"
			title="Session actions"
			aria-label={`Actions for session ${rowTitleFull(row)}`}
			aria-expanded={menuOpen}
			onclick={() => toggleRowMenu(row.sessionId)}><Icon name="ellipsis" size={14} /></button
		>
	</div>

	{#if menuOpen}
		<div class="menu" role="group" aria-label={`Actions for session ${rowTitleFull(row)}`}>
			{#each rowActions(row.archived, row.starred, remote, row.worktree !== null) as action (action.id)}
				<button
					class="action"
					class:action-danger={action.danger}
					type="button"
					title={action.hint}
					onclick={() => run(action.id)}
				>
					<Icon name={action.icon} size={14} />
					<span>{action.label}</span>
				</button>
			{/each}
		</div>
	{/if}

	{#if confirming}
		<div class="commit" role="alertdialog" aria-label="Confirm delete">
			<p class="commit-copy">
				{DELETE_CONFIRM}{#if row.worktree !== null}{' '}{DELETE_WORKTREE_NOTE}{/if}
			</p>
			<div class="commit-btns">
				<button class="btn btn-danger" type="button" onclick={() => confirmDelete()}>
					Delete
				</button>
				<button class="btn" type="button" use:autofocus onclick={closeRowMenus}>Cancel</button>
			</div>
		</div>
	{/if}

	{#if renaming}
		<div class="commit" role="group" aria-label="Rename session">
			<input
				class="rename"
				bind:this={inputEl}
				bind:value={draft}
				placeholder={UNTITLED_CHAT}
				aria-label="Session name"
				onkeydown={onRenameKey}
				onblur={commitRename}
			/>
		</div>
	{/if}

	{#if moving}
		<div class="commit" role="group" aria-label="Move to project">
			{#each targets as target (target)}
				<button
					class="target"
					type="button"
					title={target}
					onclick={() => moveRow(row.sessionId, target)}
				>
					<Icon name="folder" size={13} />
					<span class="target-name">{workspaceName(target)}</span>
				</button>
			{:else}
				<p class="commit-copy">No other project is open yet. Open one first, then move.</p>
			{/each}
			<div class="commit-btns">
				<button class="btn" type="button" onclick={closeRowMenus}>Cancel</button>
			</div>
		</div>
	{/if}

	{#if closingTree}
		<div class="commit" role="alertdialog" aria-label="Close worktree">
			{#if sessions.worktreeAsk === null}
				<p class="commit-copy">Checking the worktree…</p>
			{:else}
				<p class="commit-copy holds">{sessions.worktreeAsk}</p>
				<div class="commit-btns">
					<!-- The safe choice takes focus (TD-5405). -->
					<button class="btn" type="button" use:autofocus title={CLOSE_WORKTREE_HINTS.keep} onclick={() => closeWorktree('keep')}>
						Keep
					</button>
					<button class="btn" type="button" title={CLOSE_WORKTREE_HINTS.merge} onclick={() => closeWorktree('merge')}>
						Merge back
					</button>
					<button
						class="btn btn-danger"
						type="button"
						title={CLOSE_WORKTREE_HINTS.remove}
						onclick={() => closeWorktree('remove')}
					>
						Remove
					</button>
				</div>
			{/if}
			<div class="commit-btns">
				<button class="btn" type="button" onclick={closeRowMenus}>Cancel</button>
			</div>
		</div>
	{/if}

	{#if sessions.refusal !== null && (confirming || moving || menuOpen || closingTree)}
		<p class="refusal" role="status">{sessions.refusal}</p>
	{/if}
</div>

<style>
	.row-branch {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		min-width: 0;
		color: var(--color-ink-muted);
		font-family: var(--font-mono);
		font-size: var(--text-xs);
	}

	/* TD-5129: two lines of the matching message, under the title. */
	.row-hit {
		display: -webkit-box;
		-webkit-box-orient: vertical;
		-webkit-line-clamp: 2;
		line-clamp: 2;
		overflow: hidden;
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		white-space: normal;
	}

	.row-hit-who {
		font-weight: var(--weight-medium);
	}

	.row-branch-name {
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.wrap {
		display: flex;
		flex-direction: column;
		border-radius: var(--radius-sm);
	}

	.wrap-open {
		background: var(--color-lifted);
	}

	.row {
		display: flex;
		align-items: center;
		border-left: 2px solid transparent;
		border-radius: var(--radius-sm);
	}

	.row:hover {
		background: var(--color-lifted);
	}

	.row-active,
	.row-active:hover {
		background: var(--color-lifted);
		border-left-color: var(--color-accent);
	}

	.open {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		flex: 1;
		min-width: 0;
		text-align: left;
		border: none;
		background: transparent;
		padding: var(--space-1) var(--space-2);
		cursor: pointer;
		color: var(--color-ink);
		border-radius: var(--radius-sm);
	}

	/* The ring sits inside the row: the list clips, and a ring drawn outside
	   a 260px column is a ring drawn over the next row. */
	.open:focus-visible {
		outline-offset: -2px;
	}

	.open-offline,
	.open-offline .row-sub {
		color: var(--color-ink-muted);
	}

	/* The state dot. Its rules used to live only in SessionRail, whose
	   scoped styles stopped reaching this markup when the row moved out
	   (TD-1715) — the expanded rail drew no dots at all. Same sizes and
	   tones as the collapsed strip's. */
	.dot {
		width: var(--space-2);
		height: var(--space-2);
		border-radius: var(--radius-full);
		flex-shrink: 0;
	}

	.dot-info {
		background: var(--color-accent);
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

	/* A session waiting on an approval breathes (navigation round, 2026-09);
	   without motion the amber and the subtitle's state word carry it. */
	@media (prefers-reduced-motion: no-preference) {
		.dot--attention {
			animation: attention-pulse 1.8s var(--ease-out) infinite;
		}
	}

	@keyframes attention-pulse {
		0%,
		100% {
			box-shadow: 0 0 0 0 color-mix(in srgb, var(--color-warn) 45%, transparent);
		}
		60% {
			box-shadow: 0 0 0 5px transparent;
		}
	}

	.row-text {
		display: flex;
		flex-direction: column;
		min-width: 0;
		line-height: var(--leading-tight);
	}

	.dot {
		width: var(--space-2);
		height: var(--space-2);
		border-radius: var(--radius-full);
		flex-shrink: 0;
	}

	.dot-info {
		background: var(--color-accent);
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

	.row-title {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		font-family: var(--font-sans);
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.row-sub {
		font-size: var(--text-xs);
		font-family: var(--font-sans);
		color: var(--color-ink-muted);
		display: flex;
		gap: var(--space-1);
		white-space: nowrap;
	}

	.row-where {
		flex-shrink: 1000;
		overflow: hidden;
		text-overflow: ellipsis;
	}

	/* The word that says what the chat needs is the last to be cut off (TD-5521):
	   only a narrow rail with the whole folder gone gets to it. */
	.row-state {
		overflow: hidden;
		text-overflow: ellipsis;
		color: var(--color-ink-secondary);
	}

	/* The menu affordance stays out of the way until the row is hovered or the
	   menu is open — a rail of ellipses would read as clutter. */
	.more {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		border: none;
		background: transparent;
		color: var(--color-ink-muted);
		cursor: pointer;
		padding: var(--space-1);
		margin-right: var(--space-1);
		border-radius: var(--radius-sm);
		line-height: 1;
		opacity: 0;
	}

	.row:hover .more,
	.more:focus-visible,
	.more-open {
		opacity: 1;
	}

	.more:hover {
		color: var(--color-ink);
	}

	.menu {
		display: flex;
		flex-direction: column;
		padding: var(--space-1) var(--space-1) var(--space-2);
		animation: rise var(--dur-enter) var(--ease-out);
	}

	.action {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		width: 100%;
		text-align: left;
		border: none;
		background: transparent;
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-2);
		color: var(--color-ink);
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		cursor: pointer;
	}

	.action:hover {
		background: var(--color-ground);
	}

	.action-danger {
		color: var(--color-err);
	}

	.commit {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		padding: var(--space-1) var(--space-2) var(--space-2);
		animation: rise var(--dur-enter) var(--ease-out);
	}

	.rename {
		width: 100%;
		box-sizing: border-box;
		border: var(--border-width) solid var(--color-hairline);
		background: var(--color-ground);
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-2);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		color: var(--color-ink);
	}

	.rename:focus {
		outline: none;
		border-color: var(--color-accent);
	}

	.commit-copy {
		margin: 0;
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		line-height: var(--leading-normal);
		color: var(--color-ink-secondary);
	}

	/* One line per thing the worktree holds, names of any length (TD-5532). */
	.holds {
		white-space: pre-line;
		overflow-wrap: anywhere;
	}

	.commit-btns {
		display: flex;
		gap: var(--space-1);
	}

	.btn {
		border: var(--border-width) solid var(--color-hairline);
		background: var(--color-ground);
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-2);
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		color: var(--color-ink);
		cursor: pointer;
	}

	.btn-danger {
		border-color: var(--color-err);
		color: var(--color-err);
	}

	.target {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		width: 100%;
		text-align: left;
		border: none;
		background: transparent;
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-2);
		color: var(--color-ink);
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		cursor: pointer;
	}

	.target:hover {
		background: var(--color-ground);
	}

	.target-name {
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.refusal {
		margin: 0;
		padding: 0 var(--space-2) var(--space-2);
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		line-height: var(--leading-normal);
		color: var(--color-warn);
	}
</style>
