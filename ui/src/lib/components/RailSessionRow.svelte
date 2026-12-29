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
	import WorktreeFiles from './WorktreeFiles.svelte';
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
	import { states } from '../looks/parts';
	import { look } from '../looks/store.svelte.js';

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
	let open = $derived(menuOpen || confirming || moving || renaming || closingTree);
	let wrap: HTMLDivElement | undefined = $state();

	// What a row opens stands under it. On the last row in view that is below
	// the edge, and the press seems to do nothing: Modern and Retro bring it into
	// view, and again when the next step is higher than the one before.
	$effect(() => {
		void [menuOpen, confirming, moving, renaming, closingTree, sessions.worktreeAsk, sessions.refusalWithoutCheck];
		if (open && look.current !== 'classic') wrap?.scrollIntoView?.({ block: 'nearest' });
	});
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

<div class="wrap" data-part="rail-item" class:wrap-open={open} data-state={open ? 'open' : undefined} bind:this={wrap}>
	<div class="row" data-part="rail-row" class:row-active={active} data-state={states({ [activity]: true, active })}>
		<button
			class="open"
			data-part="rail-row-open row-button"
			class:open-offline={offline}
			data-state={offline ? 'offline' : undefined}
			type="button"
			data-rail-row={row.sessionId}
			aria-current={active ? 'true' : undefined}
			title={tooltip}
			onclick={onselect}
		>
			<span
				class="dot dot-{activityTone(activity)}"
				data-part="rail-row-dot dot"
				class:dot-live={activity === 'working'}
				data-state={activity}
				aria-hidden="true"
			></span>
			<span class="row-text" data-part="rail-row-text">
				<span class="row-title" data-part="rail-row-title" title={rowTitleFull(row)}>{rowTitleFull(row)}</span>
				<span class="row-sub" data-part="rail-row-sub">
					<span class="row-where" data-part="rail-row-where">{rowSubtitle(row)}</span>
					{#if statusWord !== null}· <span class="row-state" data-part="rail-row-state">{statusWord}</span>{/if}
				</span>
				{#if hit !== null}
					<span class="row-hit" data-part="rail-row-hit" title={`Turn ${hit.turn}, ${hit.role === 'user' ? 'you' : 'the assistant'}: ${hit.snippet}`}>
						<span class="row-hit-who" data-part="rail-row-hit-who">{hit.role === 'user' ? 'You' : 'Reply'}:</span>
						{hit.snippet}
					</span>
				{/if}
				{#if row.worktree !== null}
					<!-- TD-5126: the branch this session's worktree is on. -->
					<span class="row-branch" data-part="rail-row-branch" title={`Works in a git worktree on ${row.worktree.branch}`}>
						<Icon name="branch" size={11} />
						<span class="row-branch-name" data-part="rail-row-branch-name">{row.worktree.branch}</span>
					</span>
				{/if}
			</span>
		</button>
		<button
			class="more"
			data-part="rail-row-more icon-button"
			class:more-open={menuOpen}
			data-state={menuOpen ? 'open' : undefined}
			type="button"
			title="Session actions"
			aria-label={`Actions for session ${rowTitleFull(row)}`}
			aria-expanded={menuOpen}
			onclick={() => toggleRowMenu(row.sessionId)}><Icon name="ellipsis" size={14} /></button
		>
	</div>

	{#if menuOpen}
		<div class="menu" data-part="rail-row-menu menu" role="group" aria-label={`Actions for session ${rowTitleFull(row)}`}>
			{#each rowActions(row.archived, row.starred, remote, row.worktree !== null) as action (action.id)}
				<button
					class="action"
					data-part="rail-row-action menu-item"
					class:action-danger={action.danger}
					data-state={action.danger ? 'danger' : undefined}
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
		<div class="commit" data-part="rail-row-commit" role="alertdialog" aria-label="Confirm delete">
			<p class="commit-copy" data-part="rail-row-copy">
				{DELETE_CONFIRM}{#if row.worktree !== null}{' '}{DELETE_WORKTREE_NOTE}{/if}
			</p>
			<div class="commit-btns" data-part="rail-row-btns actions">
				<button class="btn btn-danger" data-part="rail-row-button button button-danger" type="button" onclick={() => confirmDelete()}>
					Delete
				</button>
				<button class="btn" data-part="rail-row-button button" type="button" use:autofocus onclick={closeRowMenus}>Cancel</button>
			</div>
		</div>
	{/if}

	{#if renaming}
		<div class="commit" data-part="rail-row-commit" role="group" aria-label="Rename session">
			<input
				class="rename"
				data-part="rail-row-rename field"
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
		<div class="commit" data-part="rail-row-commit" role="group" aria-label="Move to project">
			{#each targets as target (target)}
				<button
					class="target"
					data-part="rail-row-target menu-item"
					type="button"
					title={target}
					onclick={() => moveRow(row.sessionId, target)}
				>
					<Icon name="folder" size={13} />
					<span class="target-name" data-part="rail-row-target-name">{workspaceName(target)}</span>
				</button>
			{:else}
				<p class="commit-copy" data-part="rail-row-copy">No other project is open yet. Open one first, then move.</p>
			{/each}
			<div class="commit-btns" data-part="rail-row-btns actions">
				<button class="btn" data-part="rail-row-button button" type="button" onclick={closeRowMenus}>Cancel</button>
			</div>
		</div>
	{/if}

	{#if closingTree}
		<div class="commit" data-part="rail-row-commit" role="alertdialog" aria-label="Close worktree">
			{#if sessions.worktreeAsk === null}
				{#if sessions.refusal === null}<p class="commit-copy" data-part="rail-row-copy">Checking the worktree…</p>{/if}
			{:else}
				<p class="commit-copy holds" data-part="rail-row-copy">{sessions.worktreeAsk}</p>
				{#if sessions.worktreeFiles.length > 0}<WorktreeFiles />{/if}
				{#if sessions.worktreeMerging}
					<p class="commit-copy" data-part="rail-row-copy" role="status">
						Merging back. The project’s own checks run first, if it has any…
					</p>
				{/if}
				<div class="commit-btns" data-part="rail-row-btns actions">
					<!-- The safe choice takes focus (TD-5405). -->
					<button class="btn" data-part="rail-row-button button" type="button" use:autofocus title={CLOSE_WORKTREE_HINTS.keep} disabled={sessions.worktreeMerging} onclick={() => closeWorktree('keep')}>
						Keep
					</button>
					<button class="btn" data-part="rail-row-button button" type="button" title={CLOSE_WORKTREE_HINTS.merge} disabled={sessions.worktreeMerging} onclick={() => closeWorktree('merge')}>
						Merge back
					</button>
					<button
						class="btn btn-danger"
						data-part="rail-row-button button button-danger"
						type="button"
						title={CLOSE_WORKTREE_HINTS.remove}
						disabled={sessions.worktreeMerging} onclick={() => closeWorktree('remove')}
					>
						Remove
					</button>
				</div>
			{/if}
			<div class="commit-btns" data-part="rail-row-btns actions">
				<button class="btn" data-part="rail-row-button button" type="button" onclick={closeRowMenus}>Cancel</button>
			</div>
		</div>
	{/if}

	{#if sessions.refusal !== null && (confirming || moving || menuOpen || closingTree)}
		<p class="refusal" data-part="rail-row-refusal error" role="status">{sessions.refusal}</p>
		{#if closingTree && sessions.refusal === sessions.refusalWithoutCheck}
			<!-- TD-5608: a worktree has none of what git ignores, node_modules for one,
			     so a check that needs it refuses whatever the files are like. -->
			<div class="commit" data-part="rail-row-commit">
				<div class="commit-btns" data-part="rail-row-btns actions">
					<button class="btn" data-part="rail-row-button button" type="button" title={CLOSE_WORKTREE_HINTS.unchecked} onclick={() => closeWorktree('merge', true)}>
						Merge without the check
					</button>
				</div>
			</div>
		{/if}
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
		border-left: var(--row-mark) solid transparent;
		border-radius: var(--row-radius);
	}

	.row:hover {
		background: var(--row-hover-bg);
	}

	.row-active,
	.row-active:hover {
		background: var(--row-active-bg);
		border-left-color: var(--color-active-mark);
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
		padding: var(--row-pad);
		cursor: pointer;
		color: var(--color-ink);
		border-radius: var(--row-radius);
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

	.row-text {
		display: flex;
		flex-direction: column;
		min-width: 0;
		line-height: var(--leading-tight);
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
		animation: dot-pulse 1.4s step-end infinite; /* keyframes in app.css */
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
		border-color: var(--color-field-focus);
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
		white-space: pre-line;
		overflow-wrap: anywhere;
		margin: 0;
		padding: 0 var(--space-2) var(--space-2);
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		line-height: var(--leading-normal);
		color: var(--color-warn);
	}
</style>
