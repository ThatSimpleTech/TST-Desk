<script lang="ts">
	// TST Desk's own browser in the side panel (TD-5471). The page is a native
	// view the host draws over `.page`, above all HTML in the window, so this
	// pane tells the host where that area is and parks the page whenever the
	// area is hidden or HTML (a menu, a dialog) is drawn over it. Parked, the
	// page keeps running out of view.
	import { onMount, tick } from 'svelte';
	import EmptyState from './EmptyState.svelte';
	import Icon from './Icon.svelte';
	import { isTauri } from '../open-file';
	import { rightPane } from '../right-pane.svelte.js';
	import {
		browserPanel,
		dropTab,
		goTab,
		onTabEvent,
		openAddress,
		parkTab,
		placeTab,
		setTabStopped,
		tabIdFor,
		type BrowserAction,
	} from '../browser-panel.svelte.js';
	import {
		COVER_CHECK_MS,
		createPlacer,
		frameGate,
		isCovered,
		placementRect,
	} from '../browser-place';

	let { sessionId }: { sessionId: string | null } = $props();

	const inApp = isTauri();
	let tabId = $derived(tabIdFor(sessionId));
	let tab = $derived(tabId === null ? undefined : browserPanel.tabs[tabId]);
	let notice = $derived(
		tabId !== null && browserPanel.notice?.tab === tabId ? browserPanel.notice.text : null,
	);
	let page: HTMLElement | undefined = $state();
	let field: HTMLInputElement | undefined = $state();

	// What the person is typing; the field shows the page's address otherwise.
	let draft = $state<string | null>(null);

	let empty = $derived.by(() => {
		if (browserPanel.available === false) {
			return { title: 'Browser not available', body: "TST Desk's browser isn't available on this computer yet." };
		}
		if (sessionId === null) return { title: 'No chat open', body: 'Open a chat to use its browser.' };
		if (tabId === null) {
			return { title: 'On another computer', body: 'This chat runs on another computer, so its browser is there.' };
		}
		return {
			title: 'No page open',
			body: "The model's browser shows here. You can also type an address above to browse or sign in; logins are kept for later chats.",
		};
	});

	const placer = createPlacer({ place: placeTab, park: parkTab, gone: dropTab });
	const gate = frameGate(measure);

	function measure(): void {
		const id = tabId;
		if (id === null || tab === undefined || !rightPane.open || page === undefined) {
			placer.show(null);
			return;
		}
		const rect = placementRect(page.getBoundingClientRect());
		if (rect === null || isCovered(page, rect, (x, y) => document.elementsFromPoint(x, y))) {
			placer.show(null);
			return;
		}
		placer.show({ tab: id, rect });
	}

	// A chat switch, the tab opening or closing, or the pane closing can each
	// show, move or hide the page; the next frame works out which.
	$effect(() => {
		void tabId;
		void tab;
		void rightPane.open;
		if (inApp) gate.schedule();
	});

	// A half-typed address belongs to the chat it was typed in.
	$effect(() => {
		void tabId;
		draft = null;
	});

	onMount(() => {
		if (!inApp || page === undefined) return;
		const schedule = () => gate.schedule();
		// The host can park the page itself (its window hidden or closed), so
		// after focus, a visibility change, or an event saying the page is
		// elsewhere, an unchanged rectangle is placed again.
		const again = () => {
			placer.forget();
			gate.schedule();
		};
		const resize = new ResizeObserver(schedule);
		resize.observe(page);
		const mutations = new MutationObserver(schedule);
		mutations.observe(document.body, {
			childList: true,
			subtree: true,
			attributes: true,
			attributeFilter: ['class', 'style', 'hidden', 'open', 'inert'],
		});
		const interval = setInterval(schedule, COVER_CHECK_MS);
		const offEvents = onTabEvent((event) => {
			if (placer.hostMoved(event.tab, event.window, browserPanel.windowLabel)) gate.schedule();
		});
		window.addEventListener('resize', schedule);
		window.addEventListener('focus', again);
		document.addEventListener('visibilitychange', again);
		return () => {
			resize.disconnect();
			mutations.disconnect();
			clearInterval(interval);
			offEvents();
			window.removeEventListener('resize', schedule);
			window.removeEventListener('focus', again);
			document.removeEventListener('visibilitychange', again);
			gate.cancel();
			placer.show(null);
		};
	});

	function go(action: BrowserAction): void {
		if (tabId !== null) void goTab(tabId, action);
	}

	function toggleStop(): void {
		if (tabId !== null && tab !== undefined) void setTabStopped(tabId, !tab.stopped);
	}

	function fileName(path: string): string {
		return path.split(/[\\/]/).pop() || path;
	}

	async function submit(): Promise<void> {
		if (tabId === null) return;
		// Enter on an unedited field goes to the shown address again.
		if (await openAddress(tabId, draft ?? tab?.url ?? '')) draft = null;
	}

	function onFieldKeydown(event: KeyboardEvent): void {
		if (event.key === 'Enter') {
			event.preventDefault();
			void submit();
		} else if (event.key === 'Escape') {
			// The field's own layer: the global Escape must not also act.
			event.preventDefault();
			draft = null;
			void tick().then(() => field?.select());
		}
	}
</script>

<div class="browser-pane" data-part="browser">
	{#if !inApp}
		<EmptyState icon="globe" title="Browser" body="The browser works in the TST Desk app." />
	{:else}
		<div class="toolbar" data-part="browser-toolbar" role="toolbar" aria-label="Browser">
			<button
				class="nav"
				data-part="browser-nav icon-button"
				type="button"
				aria-label="Back"
				title="Back"
				disabled={tab === undefined}
				onclick={() => go('back')}><Icon name="chevron-left" size={16} /></button
			>
			<button
				class="nav"
				data-part="browser-nav icon-button"
				type="button"
				aria-label="Forward"
				title="Forward"
				disabled={tab === undefined}
				onclick={() => go('forward')}><Icon name="chevron-right" size={16} /></button
			>
			<button
				class="nav"
				data-part="browser-nav icon-button"
				type="button"
				aria-label="Reload"
				title="Reload"
				disabled={tab === undefined}
				onclick={() => go('reload')}><Icon name="retry" size={14} /></button
			>
			<input
				bind:this={field}
				class="address"
				data-part="browser-address field"
				type="text"
				aria-label="Address"
				placeholder="Type an address or search"
				spellcheck="false"
				autocomplete="off"
				autocapitalize="off"
				disabled={tabId === null || browserPanel.available === false}
				value={draft ?? tab?.url ?? ''}
				oninput={(event) => (draft = event.currentTarget.value)}
				onkeydown={onFieldKeydown}
			/>
			<!-- The person's own brake (TD-5471), in the toolbar so the page can
			     never cover it. The host holds it, not the daemon. -->
			<button
				class="stop"
				data-part="browser-stop button"
				class:stop--stopped={tab?.stopped === true}
				data-state={(tab?.stopped === true) ? 'stopped' : undefined}
				type="button"
				disabled={tab === undefined}
				onclick={toggleStop}
				>{#if tab?.stopped}Resume{:else}<Icon name="stop" size={12} filled /> Stop{/if}</button
			>
		</div>
		{#if tab?.stopped}
			<p class="stopped" data-part="browser-stopped" role="status">
				Stopped. The model can't use the browser in this chat until you press Resume.
			</p>
		{/if}
		{#if tab !== undefined}
			<p class="title" data-part="browser-title title" title={tab.title}>
				{#if tab.loading}<span class="loading" data-part="browser-loading">Loading…</span>{/if}
				{tab.title || tab.url}
			</p>
			{#if tab.downloads.length > 0}
				<p class="downloads" data-part="browser-downloads" title={tab.downloads.join('\n')}>
					Downloaded: {tab.downloads.map(fileName).join(', ')}
				</p>
			{/if}
		{/if}
		{#if notice !== null}
			<p class="notice" data-part="browser-notice notice" role="alert">{notice}</p>
		{/if}
		<div class="page" data-part="browser-page" bind:this={page} aria-busy={tab?.loading ?? false}>
			{#if tab === undefined}
				<EmptyState icon="globe" title={empty.title} body={empty.body} />
			{/if}
		</div>
	{/if}
</div>

<style>
	.browser-pane {
		display: flex;
		flex-direction: column;
		min-height: 0;
	}

	.toolbar {
		display: flex;
		align-items: center;
		gap: var(--space-1);
		padding: var(--space-2) var(--space-3);
		flex-shrink: 0;
	}

	.nav {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		padding: var(--space-1);
		border: none;
		border-radius: var(--radius-md);
		background: transparent;
		color: var(--color-ink-secondary);
		cursor: pointer;
	}

	.nav:hover:not(:disabled) {
		background: var(--color-sunken);
		color: var(--color-ink);
	}

	.nav:disabled {
		color: var(--color-ink-muted);
		cursor: default;
	}

	.address {
		flex: 1;
		min-width: 0;
		padding: var(--space-1) var(--space-2);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-sunken);
		color: var(--color-ink);
		font-size: var(--text-sm);
	}

	.title,
	.notice,
	.stopped,
	.downloads {
		margin: 0;
		padding: 0 var(--space-3) var(--space-2);
		font-size: var(--text-xs);
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
		flex-shrink: 0;
	}

	.title {
		color: var(--color-ink-secondary);
	}

	.loading {
		margin-right: var(--space-1);
		color: var(--color-ink-muted);
	}

	.notice {
		color: var(--color-err);
		white-space: normal;
	}

	.stopped {
		color: var(--color-warn);
		white-space: normal;
	}

	.downloads {
		color: var(--color-ink-muted);
	}

	.stop {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		flex-shrink: 0;
		padding: var(--space-1) var(--space-2);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: transparent;
		color: var(--color-ink);
		font-size: var(--text-sm);
		cursor: pointer;
	}

	.stop:hover:not(:disabled) {
		background: var(--color-sunken);
	}

	.stop:disabled {
		color: var(--color-ink-muted);
		cursor: default;
	}

	.stop--stopped {
		border-color: var(--color-warn);
		color: var(--color-warn);
	}

	/* The page sits over this area; a parked page leaves it showing. */
	.page {
		flex: 1;
		min-height: 0;
		border-top: var(--border-width) solid var(--color-hairline);
		background: var(--color-ground);
	}
</style>
