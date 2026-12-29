<script lang="ts">
	// Workspace name button and its recents menu (TD-1103).
	//
	// Split out of TitleBar so neither file crowds the ~400-line ceiling
	// (AGENTS §6). Presentational: the recents list and the open/closed state
	// stay in the workspaces store, which this only reads and dispatches to.
	import { session, workspaceName } from '../session-status.svelte.js';
	import {
		workspaces,
		visibleRecents,
		openRecent,
		hideRecent,
		toggleWorkspaceMenu,
		closeWorkspaceMenu,
		startWorkspaces,
	} from '../workspaces.svelte.js';
	import { onMount } from 'svelte';
	import { machineNameFor } from '../machines.svelte.js';
	import { isTauri } from '../open-file';
	import { pickFolder } from '../pick-folder';
	import Icon from './Icon.svelte';

	interface Props {
		/** Directory picker, injectable for tests. Defaults to the computer's own dialog. */
		pickDirectory?: () => Promise<string | null>;
	}
	let { pickDirectory }: Props = $props();

	// A phone has no dialog for the computer's folders (TD-5575).
	const canPick = $derived(pickDirectory !== undefined || isTauri());

	async function pick(): Promise<void> {
		const path = await (pickDirectory ?? pickFolder)();
		if (path !== null) openRecent(path);
	}

	onMount(() => startWorkspaces());

	function onBackdropKeydown(event: KeyboardEvent): void {
		if (event.key === 'Escape') closeWorkspaceMenu();
	}

	let displayName = $derived(
		session.workspacePath !== null ? workspaceName(session.workspacePath) : null,
	);

	// Another computer's session: its folder is there, and the menu and the
	// folder dialog are this computer's (TD-5015). The name stays readable.
	let remoteName = $derived(machineNameFor(session.sessionId));
	let buttonTitle = $derived(
		remoteName !== null
			? `${session.workspacePath ?? ''} on ${remoteName}`.trim()
			: (session.workspacePath ?? 'Open a workspace'),
	);
</script>

<!-- The name opens the recents menu (TD-1103 quick switch + per-entry remove);
     the folder entry in the menu is the picker. -->
<div class="ws-wrap" data-part="workspace-picker">
	<button
		class="workspace"
		data-part="workspace-button row-button"
		type="button"
		aria-haspopup="menu"
		aria-expanded={workspaces.menuOpen}
		onclick={toggleWorkspaceMenu}
		disabled={remoteName !== null}
		title={buttonTitle}
	>
		<span class="folder" data-part="workspace-folder"><Icon name="folder" size={12} /></span>
		<span>{displayName ?? 'Open workspace…'}</span>
		<span class="chevron" data-part="workspace-chevron" aria-hidden="true"><Icon name="chevron-down" size={10} /></span>
	</button>

	{#if workspaces.menuOpen && remoteName === null}
		<button
			class="ws-backdrop"
			data-part="workspace-backdrop"
			type="button"
			tabindex="-1"
			aria-hidden="true"
			onclick={closeWorkspaceMenu}
			onkeydown={onBackdropKeydown}
		></button>
		<div class="ws-menu" data-part="workspace-menu menu" role="menu" aria-label="Recent workspaces">
			{#each visibleRecents() as recent (recent.path)}
				<div class="ws-row" data-part="workspace-row" role="none">
					<button
						class="ws-switch"
						data-part="workspace-switch menu-item"
						type="button"
						role="menuitem"
						title={recent.path}
						onclick={() => openRecent(recent.path)}
					>
						<span class="ws-name" data-part="workspace-name">{workspaceName(recent.path)}</span>
						<span class="ws-path" data-part="workspace-path">{recent.path}</span>
					</button>
					<button
						class="ws-remove"
						data-part="workspace-remove menu-item"
						type="button"
						role="menuitem"
						aria-label="Remove {workspaceName(recent.path)} from recents"
						title="Remove from recents"
						onclick={() => hideRecent(recent.path)}
					><Icon name="x" size={10} /></button>
				</div>
			{/each}
			{#if visibleRecents().length > 0}
				<div class="ws-sep" data-part="workspace-sep" aria-hidden="true"></div>
			{/if}
			{#if canPick}
				<button class="ws-open" data-part="workspace-open menu-item" type="button" role="menuitem" onclick={pick}>
					<Icon name="folder" size={12} /> Open folder…
				</button>
			{:else}
				<p class="ws-elsewhere" data-part="workspace-elsewhere hint">Other folders are opened on the computer.</p>
			{/if}
		</div>
	{/if}
</div>

<style>
	.ws-wrap {
		position: relative;
	}

	.workspace {
		display: inline-flex;
		align-items: center;
		gap: var(--space-2);
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-md);
		padding: var(--space-1) var(--space-2);
		cursor: pointer;
		max-width: 20rem;
		overflow: hidden;
		white-space: nowrap;
	}

	.workspace:hover:not(:disabled) {
		background: var(--color-sunken);
	}

	.workspace:disabled {
		cursor: default;
	}

	.folder {
		display: inline-flex;
		flex-shrink: 0;
		color: var(--color-ink-secondary);
	}

	.chevron {
		display: inline-flex;
		color: var(--color-ink-secondary);
	}

	.ws-backdrop {
		position: fixed;
		inset: 0;
		z-index: 19;
		background: transparent;
		border: 0;
		cursor: default;
	}

	.ws-menu {
		position: absolute;
		top: calc(100% + var(--space-1));
		left: 0;
		z-index: 20;
		min-width: 16rem;
		max-width: min(26rem, calc(100vw - 2rem));
		background: var(--color-lifted);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-md);
		box-shadow: var(--shadow-lg);
		padding: var(--space-1);
	}

	.ws-row {
		display: flex;
		align-items: center;
	}

	.ws-switch {
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		flex: 1;
		min-width: 0;
		gap: 1px;
		background: transparent;
		border: 0;
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-2);
		cursor: pointer;
		text-align: left;
	}

	.ws-switch:hover {
		background: var(--color-sunken);
	}

	.ws-name {
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
	}

	.ws-path {
		font-size: 10px;
		font-family: var(--font-mono);
		color: var(--color-ink-secondary);
		max-width: 100%;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.ws-remove {
		background: transparent;
		border: 0;
		color: var(--color-ink-muted);
		font-size: 10px;
		padding: var(--space-1);
		cursor: pointer;
		border-radius: var(--radius-sm);
		flex-shrink: 0;
	}

	.ws-remove:hover {
		color: var(--color-err);
		background: var(--color-sunken);
	}

	.ws-sep {
		border-top: 1px solid var(--color-hairline);
		margin: var(--space-1) 0;
	}

	.ws-open {
		display: block;
		width: 100%;
		background: transparent;
		border: 0;
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-2);
		font-size: var(--text-xs);
		color: var(--color-ink);
		cursor: pointer;
		text-align: left;
	}

	.ws-elsewhere {
		margin: 0;
		padding: var(--space-1) var(--space-2);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.ws-open:hover {
		background: var(--color-sunken);
	}
</style>
