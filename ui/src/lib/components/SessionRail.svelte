<script lang="ts">
	// Session rail (TD-1701): the collapsible session list at the window's
	// left edge — "the collapsible chat history on the left, like Claude."
	// Expanded it's a 260px column with a filter field, a New action, and the
	// workspace's sessions newest-first; collapsed it's a 48px icon strip of
	// state dots. All data comes from the sessions store; rows are keyed by
	// session id and the daemon's list is the only source of rows.
	//
	// TD-1712 gave it its information architecture: function surfaces grouped
	// above, session history sectioned below with a count badge, and the
	// account/settings row anchored bottom-left. The grouping rules are pure
	// (../rail.ts) — this file only renders them.
	//
	// TD-1715 added the row lifecycle affordances and the archived shelf. The
	// rows themselves moved to RailSessionRow, which owns a row's menu/confirm
	// states; this file stayed the list.
	import { onMount } from 'svelte';
	import Icon from './Icon.svelte';
	import RailFunctions from './RailFunctions.svelte';
	import RailAccount from './RailAccount.svelte';
	import EmptyState from './EmptyState.svelte';
	import RailSessionRow from './RailSessionRow.svelte';
	import RailMachineSection from './RailMachineSection.svelte';
	import { chat } from '../chat-store.svelte.js';
	import { hub } from '../hub.svelte.js';
	import { THIS_COMPUTER, railSections as computerSections, stripRows } from '../machines';
	import { machines } from '../machines.svelte.js';
	import { isTauri } from '../open-file';
	import { remoteAttach } from '../remote-attach.svelte.js';
	import {
		archivedToggle,
		attentionCount,
		attentionHint,
		emptyRowsCopy,
		groupRowsForRail,
		railSections,
		starredToggle
	} from '../rail';
	import { toggleArchivedView, toggleStarredOnly } from '../session-actions.svelte.js';
	import {
		sessions,
		startSessions,
		setFilter,
		visibleRows,
		shelfRowCount,
		setCollapsed,
		toggleCollapsed,
		selectRow,
		newSession,
		openFirstWaiting,
		activityTone,
		liveActivity,
		liveWord,
		rowTitleFull,
		type SessionRow,
	} from '../sessions.svelte.js';
	import { rightPane } from '../right-pane.svelte.js';
	import { DIVIDER_HIT_MIN_PX, attachDragListeners } from '../splitpane';
	import {
		COLLAPSED_RAIL_PX,
		DEFAULT_RAIL_PX,
		MIN_RAIL_PX,
		RAIL_KEYBOARD_STEP_PX,
		clampRailPx,
		railMaxPx,
		readPersistedRailPx,
		resolveRailDrag,
		writePersistedRailPx
	} from '../rail-width';
	import { states } from '../looks/parts';
	// Modern lays the window out as a grid, where only a width counts (TD-5567).
	import { look } from '../looks/store.svelte.js';

	interface Props {
		/** Only where the list is a panel over the chat, as on a phone: puts the
		 *  panel away, once a chat was picked or by its own button. */
		onclose?: () => void;
	}
	let { onclose }: Props = $props();

	function pick(id: string): void {
		selectRow(id);
		// The chat that is open already changes nothing else.
		onclose?.();
	}

	onMount(() => startSessions());

	// TD-4826: the rail's width is user-adjustable, so the conversation pane can
	// be widened from its left edge too (the chat|activity divider already
	// covers the right). Dragging narrower than COLLAPSE_THRESHOLD_PX snaps it
	// into the 48px icon strip; dragging right from the icon strip expands it.
	let railPx = $state(DEFAULT_RAIL_PX);
	let dragging = $state(false);
	let expandedBeforeDrag = DEFAULT_RAIL_PX;

	let railRoot: HTMLElement | undefined = $state();
	let detachDrag: (() => void) | null = null;

	function layoutMax(): number {
		if (typeof window === 'undefined') return MIN_RAIL_PX;
		return railMaxPx(window.innerWidth, rightPane.open);
	}

	function persist() {
		writePersistedRailPx(window.localStorage, railPx);
	}

	function onDividerDown(e: PointerEvent) {
		if (dragging) return;
		e.preventDefault();
		dragging = true;
		expandedBeforeDrag = railPx;
		(e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
		detachDrag = attachDragListeners(window, onDividerMove, onDividerUp);
	}

	function onDividerMove(e: PointerEvent) {
		if (!dragging) return;
		const raw = e.clientX - (railRoot?.getBoundingClientRect().left ?? 0);
		const next = resolveRailDrag(raw, layoutMax());
		if (next.collapsed) {
			sessions.collapsed = true;
		} else {
			sessions.collapsed = false;
			railPx = next.widthPx;
		}
	}

	function onDividerUp() {
		if (!dragging) return;
		dragging = false;
		detachDrag?.();
		detachDrag = null;
		// Persist once the drag settles. When collapsed by dragging, preserve the
		// previous expanded width so clicking Expand restores it comfortably.
		setCollapsed(sessions.collapsed);
		if (sessions.collapsed) {
			railPx = expandedBeforeDrag;
		} else {
			persist();
		}
	}

	function onDividerKeydown(e: KeyboardEvent) {
		if (e.key === 'ArrowLeft') {
			if (sessions.collapsed) return;
			if (railPx <= MIN_RAIL_PX) {
				setCollapsed(true);
			} else {
				railPx = clampRailPx(railPx - RAIL_KEYBOARD_STEP_PX, layoutMax());
				persist();
			}
		} else if (e.key === 'ArrowRight') {
			if (sessions.collapsed) {
				setCollapsed(false);
				railPx = clampRailPx(railPx, layoutMax());
			} else {
				railPx = clampRailPx(railPx + RAIL_KEYBOARD_STEP_PX, layoutMax());
			}
			persist();
		} else {
			return;
		}
		e.preventDefault();
	}

	let effectivePx = $derived(clampRailPx(railPx, layoutMax()));

	// Restore the persisted width on mount; a drag still in flight when the
	// rail unmounts must not leave window listeners behind.
	onMount(() => {
		railPx = clampRailPx(readPersistedRailPx(window.localStorage), layoutMax());
		return () => {
			detachDrag?.();
			detachDrag = null;
		};
	});

	function activeTitle(row: SessionRow): string {
		return `${rowTitleFull(row)} · ${liveWord(row)}`;
	}

	let rows = $derived(visibleRows());
	let showAll = $state(false);
	let filtering = $derived(sessions.filter.trim() !== '');
	// Show Starred + compact Recent section by default; older chats stay one click away.
	let display = $derived(
		groupRowsForRail(rows, {
			showAll,
			activeId: chat.sessionId,
			filtering,
			archivedView: sessions.showArchived,
			starredOnly: sessions.showStarredOnly,
		})
	);
	let groups = $derived(display.groups);
	// TD-5015: once another computer is paired the list splits into one
	// block per computer, this one first (a phone names it after its hub).
	// With none, `paired` is false and the markup below is the old list.
	let paired = $derived(machines.list.length > 0);
	let localTitle = $derived(
		isTauri() ? THIS_COMPUTER : (hub.desktopName ?? remoteAttach.desktopName ?? THIS_COMPUTER)
	);
	let computers = $derived(paired ? computerSections(rows, machines.list, localTitle) : []);
	let strip = $derived(stripRows(rows, machines.list));
	// The history section badges what it actually lists, so the count can
	// never disagree with the rows under it — and its heading names the shelf
	// you are on, which is the only thing distinguishing the two.
	let history = $derived(railSections(rows.length, sessions.showArchived)[1]);
	let shelfToggle = $derived(archivedToggle(sessions.showArchived));
	let starToggle = $derived(starredToggle(sessions.showStarredOnly));
	let emptyCopy = $derived(
		emptyRowsCopy(
			sessions.showArchived,
			sessions.filter.trim() !== '',
			shelfRowCount() > 0,
			sessions.showStarredOnly
		)
	);
	// Sessions waiting for the person, archived ones aside, counted across the
	// workspace so a wait in a session you are not looking at shows from any
	// other — and from the collapsed strip. The count opens the first of them.
	let attention = $derived(attentionCount(sessions.rows));

	// ↑ / ↓ inside the list walk the rows (RailSessionRow marks each attach
	// button with data-rail-row), wrapping at the ends. Enter and Space stay
	// the button's own click; Tab still leaves the list. The rename field
	// is not a row, so its arrows keep moving the caret.
	function onListKeydown(e: KeyboardEvent): void {
		if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
		const list = e.currentTarget as HTMLElement;
		const buttons = Array.from(list.querySelectorAll<HTMLButtonElement>('[data-rail-row]'));
		const at = buttons.indexOf(e.target as HTMLButtonElement);
		if (at < 0) return;
		e.preventDefault();
		const step = e.key === 'ArrowDown' ? 1 : -1;
		buttons[(at + step + buttons.length) % buttons.length]?.focus();
	}
</script>

<aside
	class="rail"
	data-part="rail"
	class:collapsed={sessions.collapsed}
	class:dragging
	data-state={states({ collapsed: sessions.collapsed, dragging })}
	aria-label="Sessions"
	bind:this={railRoot}
	style={!sessions.collapsed ? `flex-basis: ${effectivePx}px${look.current === 'modern' ? `; width: ${effectivePx}px` : ''}` : undefined}
>
	{#if sessions.collapsed}
		<!-- Icon strip: expand, New, then one dot per session. -->
		<button
			class="icon-btn"
			data-part="rail-icon-button icon-button"
			type="button"
			title="Show sessions"
			aria-label="Show sessions"
			onclick={toggleCollapsed}><Icon name="panel-left" size={16} /></button
		>
		<button
			class="icon-btn"
			data-part="rail-icon-button icon-button"
			type="button"
			title="New session (⌘N / Ctrl+N)"
			aria-label="New session"
			disabled={chat.sessionId === null && sessions.rows.length === 0}
			onclick={() => newSession()}><Icon name="plus" size={16} /></button
		>
		<RailFunctions compact />
		{#if attention > 0}
			<span role="status">
				<button
					class="mini-attention"
					data-part="rail-mini-attention"
					type="button"
					title={attentionHint(attention)}
					aria-label={attentionHint(attention)}
					onclick={openFirstWaiting}>{attention}</button
				>
			</span>
		{/if}
		<div class="mini-list" data-part="rail-mini-list">
			{#each strip as row (row.sessionId)}
				<button
					class="mini"
					data-part="rail-mini"
					class:mini-active={row.sessionId === chat.sessionId}
					data-state={row.sessionId === chat.sessionId ? 'active' : undefined}
					type="button"
					title={activeTitle(row)}
					aria-label={`Attach to session ${rowTitleFull(row)} (${liveWord(row)})`}
					aria-current={row.sessionId === chat.sessionId ? 'true' : undefined}
					onclick={() => selectRow(row.sessionId)}
				>
					<span
						class="dot dot-{activityTone(liveActivity(row))}"
						data-part="rail-dot dot"
						class:dot-live={liveActivity(row) === 'working'}
						data-state={liveActivity(row)}
						aria-hidden="true"
					></span>
				</button>
			{/each}
		</div>
		<RailAccount compact />
	{:else}
		<div class="head" data-part="rail-head">
			<div class="filter" data-part="rail-filter field">
				<span class="filter-icon" data-part="rail-filter-icon" aria-hidden="true"><Icon name="search" size={13} /></span>
				<input
					data-part="field-bare"
					type="text"
					placeholder="Search sessions"
					aria-label="Filter sessions"
					value={sessions.filter}
					oninput={(e) => setFilter(e.currentTarget.value)}
					onkeydown={(e) => {
						// Escape clears a filter first, and goes no further (TD-5406).
						if (e.key !== 'Escape' || sessions.filter === '') return;
						e.preventDefault();
						e.stopPropagation();
						setFilter('');
					}}
				/>
			</div>
			<button
				class="icon-btn"
				data-part="rail-icon-button icon-button"
				type="button"
				title="New session (⌘N / Ctrl+N)"
				aria-label="New session"
				disabled={chat.sessionId === null && sessions.rows.length === 0}
				onclick={() => newSession()}><Icon name="plus" size={16} /></button
			>
			<button
				class="icon-btn"
				data-part="rail-icon-button icon-button"
				type="button"
				title="Hide sessions"
				aria-label="Hide sessions"
				onclick={onclose ?? toggleCollapsed}><Icon name="panel-left" size={16} /></button
			>
		</div>
		<RailFunctions />
		<div class="section-head" data-part="rail-section-head">
			<span class="section-label" data-part="rail-section-label section-label">{history.label}</span>
			{#if history.badge !== null}
				<span class="badge" data-part="rail-badge badge">{history.badge}</span>
			{/if}
			{#if attention > 0}
				<span role="status">
					<button
						class="badge badge--attention"
						data-part="rail-badge badge"
						type="button"
						title={attentionHint(attention)}
						aria-label={attentionHint(attention)}
						onclick={openFirstWaiting}
					>
						{attention} waiting
					</button>
				</span>
			{/if}
			<div class="shelf-group" data-part="rail-shelf-group">
				<button
					class="shelf"
					data-part="rail-shelf link-button"
					type="button"
					title={starToggle.hint}
					aria-label={starToggle.hint}
					aria-pressed={sessions.showStarredOnly}
					onclick={toggleStarredOnly}
				>
					<Icon name="star" size={13} filled={sessions.showStarredOnly} />
				</button>
				<button
					class="shelf"
					data-part="rail-shelf link-button"
					type="button"
					title={shelfToggle.hint}
					aria-label={shelfToggle.hint}
					aria-pressed={sessions.showArchived}
					onclick={toggleArchivedView}
				>
					<Icon name="archive" size={13} />
				</button>
			</div>
		</div>
		<!-- svelte-ignore a11y_no_static_element_interactions -->
		<div class="list" data-part="rail-list" onkeydown={onListKeydown}>
			{#if paired}
				{#each computers as section (section.id)}
					<RailMachineSection
						{section}
						activeId={chat.sessionId}
						{emptyCopy}
						{filtering}
						archivedView={sessions.showArchived}
						starredOnly={sessions.showStarredOnly}
						onselect={pick}
					/>
				{/each}
			{:else}
				{#each groups as group (group.id)}
					<div class="group" data-part="rail-group" role="group" aria-label={group.label}>
						<span class="group-label" data-part="rail-group-label section-label">{group.label}</span>
						{#each group.rows as row (row.sessionId)}
							<RailSessionRow
								{row}
								active={row.sessionId === chat.sessionId}
								onselect={() => pick(row.sessionId)}
							/>
						{/each}
					</div>
				{:else}
					<EmptyState compact body={emptyCopy} />
				{/each}
				{#if display.hiddenCount > 0}
					<button
						class="show-all"
						data-part="rail-show-all link-button"
						type="button"
						onclick={() => (showAll = true)}
					>
						Show all ({display.hiddenCount} more)
					</button>
				{:else if showAll && display.canCollapse}
					<button
						class="show-all"
						data-part="rail-show-all link-button"
						type="button"
						onclick={() => (showAll = false)}
					>
						Show recent
					</button>
				{/if}
			{/if}
		</div>
		<RailAccount />
	{/if}
	<!-- Width divider (TD-4826): always reachable so dragging left collapses to
	     icons and dragging right from icon mode expands back out. -->
	<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
	<div
		class="resize-handle"
		data-part="rail-resize"
		role="separator"
		tabindex="0"
		aria-orientation="vertical"
		aria-label="Session rail width"
		title="Drag to resize · double-click to toggle icons"
		aria-valuenow={sessions.collapsed ? COLLAPSED_RAIL_PX : effectivePx}
		aria-valuemin={COLLAPSED_RAIL_PX}
		aria-valuemax={layoutMax()}
		style={`--divider-hit: ${Math.max(DIVIDER_HIT_MIN_PX, 10)}px;`}
		onpointerdown={onDividerDown}
		ondblclick={() => toggleCollapsed()}
		onkeydown={onDividerKeydown}
	></div>
</aside>

<style>
	.rail {
		flex: 0 0 260px;
		position: relative;
		display: flex;
		flex-direction: column;
		min-width: 0;
		min-height: 0;
		background: var(--color-sunken);
		border-right: var(--border-width) solid var(--color-hairline);
		transition: flex-basis var(--transition-base);
	}

	.rail.collapsed {
		flex-basis: 48px;
		align-items: center;
		gap: var(--space-1);
		padding: var(--space-2) 0;
	}

	/* A drag must move 1:1 with the pointer — no basis transition mid-drag. */
	.rail.dragging {
		transition: none;
		user-select: none;
	}

	/* Width divider (TD-4826): centered on the rail's right border with a wide
	   hit target so dragging to resize or collapse to icons feels effortless. */
	.resize-handle {
		position: absolute;
		top: 0;
		bottom: 0;
		right: calc(var(--divider-hit) / -2);
		width: var(--divider-hit);
		cursor: col-resize;
		touch-action: none;
		z-index: 10;
	}

	.resize-handle::after {
		content: "";
		position: absolute;
		top: 0;
		bottom: 0;
		left: 50%;
		width: 2px;
		transform: translateX(-50%);
		background: transparent;
		transition: background var(--transition-fast);
	}

	.resize-handle:hover::after,
	.resize-handle:focus-visible::after,
	.rail.dragging .resize-handle::after {
		background: var(--color-active-mark);
	}

	/* ── Section heading + count badge (TD-1712) ───────────────────── */

	.section-head {
		display: flex;
		align-items: center;
		gap: var(--space-1);
		min-width: 0;
		padding: var(--space-2) var(--space-2) var(--space-1);
		margin: 0 var(--space-2);
		border-top: var(--border-width) solid var(--color-hairline);
		flex-shrink: 0;
	}

	.section-label {
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		/* Matches the timeline's uppercase kind label. */
		letter-spacing: var(--label-tracking);
		text-transform: var(--label-case);
		color: var(--color-ink-muted);
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}

	.badge {
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: 0 var(--space-2);
		line-height: var(--leading-relaxed);
	}

	/* How many sessions are waiting on you, and the way to the first one
	   (TD-5523). Amber like the state dot, a tint with ink on it, which holds
	   up in both themes. */
	.badge--attention {
		color: var(--color-ink);
		background: color-mix(in srgb, var(--color-warn) 22%, var(--color-lifted));
		border-color: var(--color-warn);
		white-space: nowrap;
		cursor: pointer;
	}

	.badge--attention:hover,
	.mini-attention:hover {
		background: color-mix(in srgb, var(--color-warn) 38%, var(--color-lifted));
	}

	/* Shelf toggle (TD-1715): the heading says where you are, this says where
	   the click goes. Pushed right so it never crowds the count. */
	.shelf-group {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		margin-left: auto;
	}

	.shelf {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		border: none;
		background: transparent;
		border-radius: var(--radius-sm);
		padding: 0 var(--space-1);
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		cursor: pointer;
		line-height: var(--leading-relaxed);
	}

	.shelf:hover,
	.shelf[aria-pressed='true'] {
		color: var(--color-ink);
		background: var(--color-lifted);
	}

	/* ── Header (expanded) ─────────────────────────────────────────── */

	.head {
		display: flex;
		align-items: center;
		gap: var(--space-1);
		padding: var(--space-2) var(--space-2) var(--space-1);
	}

	.filter {
		flex: 1;
		min-width: 0;
		display: flex;
		align-items: center;
		gap: var(--space-1);
		background: var(--color-ground);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		padding: 0 var(--space-2);
		color: var(--color-ink-muted);
	}

	/* The input drops its own ring (below); the field's border carries focus. */
	.filter:focus-within {
		border-color: var(--color-field-focus);
	}

	.filter input {
		flex: 1;
		min-width: 0;
		border: none;
		background: transparent;
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		color: var(--color-ink);
		padding: var(--space-1) 0;
		outline: none;
	}

	.filter input::placeholder {
		color: var(--color-ink-muted);
	}

	.filter-icon {
		display: inline-flex;
		line-height: 1;
	}

	/* ── Icon buttons (both modes) ─────────────────────────────────── */

	.icon-btn {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		border: none;
		background: transparent;
		color: var(--color-ink-secondary);
		cursor: pointer;
		padding: var(--space-1);
		border-radius: var(--radius-sm);
		line-height: 1;
	}

	.icon-btn:hover:not(:disabled) {
		background: var(--color-lifted);
		color: var(--color-ink);
	}

	.icon-btn:disabled {
		color: var(--color-ink-muted);
		cursor: default;
		opacity: 0.6;
	}

	/* ── Session rows (expanded) ───────────────────────────────────── */

	.list {
		flex: 1;
		min-height: 0;
		overflow-y: auto;
		padding: 0 var(--space-2) var(--space-2);
		display: flex;
		flex-direction: column;
	}

	.group {
		display: flex;
		flex-direction: column;
	}

	/* Day headings sit in sentence case, one step quieter than the section
	   heading above them: they divide the list, they don't name it. */
	.group-label {
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		padding: var(--space-3) var(--space-2) var(--space-1);
	}

	.group:first-child .group-label {
		padding-top: var(--space-1);
	}

	.show-all {
		align-self: flex-start;
		margin: var(--space-1) var(--space-2) var(--space-2);
		padding: var(--space-1) var(--space-2);
		border: none;
		border-radius: var(--radius-sm);
		background: transparent;
		color: var(--color-ink-secondary);
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		cursor: pointer;
	}

	.show-all:hover {
		background: var(--color-lifted);
		color: var(--color-ink);
	}

	/* ── Icon strip (collapsed) ────────────────────────────────────── */

	/* The strip's one number: sessions waiting on you, same tint as the
	   badge in the expanded rail. */
	.mini-attention {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		min-width: 1.25rem;
		height: 1.25rem;
		padding: 0 var(--space-1);
		border: var(--border-width) solid var(--color-warn);
		border-radius: var(--radius-pill);
		background: color-mix(in srgb, var(--color-warn) 22%, var(--color-lifted));
		color: var(--color-ink);
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		font-variant-numeric: tabular-nums;
		cursor: pointer;
	}

	.mini-list {
		display: flex;
		flex-direction: column;
		align-items: center;
		gap: var(--space-1);
		flex: 1;
		min-height: 0;
		overflow-y: auto;
		width: 100%;
		padding-top: var(--space-1);
	}

	.mini {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		width: 28px;
		height: 28px;
		border: 2px solid transparent;
		border-radius: var(--radius-full);
		background: transparent;
		cursor: pointer;
	}

	.mini:hover {
		background: var(--color-lifted);
	}

	.mini-active {
		border-color: var(--color-active-mark);
		background: var(--color-lifted);
	}

	/* ── State dot (both modes) ────────────────────────────────────── */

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

	/* A waiting session's dot breathes. The strip has no words, so the
	   motion is what says "this one needs you"; without motion the amber
	   and the count above carry it. */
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
</style>
