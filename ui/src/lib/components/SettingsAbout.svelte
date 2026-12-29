<script lang="ts">
	// Settings → About (TD-4704, TD-4837). The version and the update
	// snapshot come from the host. Automatic checks are on until this
	// switch says otherwise. TD-5425: "Save a support bundle…" lives here.
	import pkg from '../../../package.json';
	import DataBackupPanel from './DataBackupPanel.svelte';
	import ManagedNote from './ManagedNote.svelte';
	import SupportBundlePanel from './SupportBundlePanel.svelte';
	import UndoSpacePanel from './UndoSpacePanel.svelte';
	import { managedNote, updatesManaged } from '../managed';
	import { settings } from '../settings.svelte.js';
	import {
		checkForUpdates,
		openReleasePage,
		openUpdateInstaller,
		restartNow,
		restartToUpdate,
		setAutomaticUpdates,
		update,
	} from '../update.svelte';
	import { actionLabel, bannerText } from '../update-status';
	import { states } from '../looks/parts';
	import SheetGroup from './SheetGroup.svelte';
	// Each switch is named by its title, not its On/Off text (TD-5412, A11Y-06).
	const uid = $props.id();

	let status = $derived(update.status);
	// TD-5419: when the organisation's policy decides, the switch shows its
	// answer (a file that cannot be read turns checks off) and holds still.
	let managed = $derived(updatesManaged(settings.managed));
	let automatic = $derived(
		managed ? (settings.managed?.automatic_updates ?? false) : (status?.automatic ?? true),
	);
	let channelPin = $derived(
		// The daemon sends the line the updater keeps, broken file or not.
		settings.managed && settings.managed.state !== 'ignored'
			? (settings.managed.channel_pin ?? null)
			: null,
	);
	let busy = $derived(status?.phase === 'checking' || status?.phase === 'downloading');
	let version = $derived(status?.current ?? pkg.version);

	function checkLabel(): string {
		if (status?.phase === 'checking') return 'Checking…';
		if (status?.phase === 'downloading') return 'Downloading…';
		return 'Check for updates';
	}
</script>

<p class="version" data-part="settings-version">TST Desk {version}</p>

<SheetGroup title="Updates">
<div class="row" data-part="settings-row settings-tick">
	<div>
		<p class="title" data-part="settings-title title" id="{uid}-switch-1">Automatic updates</p>
		<p class="hint" data-part="settings-hint hint" id="{uid}-switch-1-help">
			{automatic
				? 'Checks GitHub releases and refreshes model metadata in the background.'
				: 'Manual only — nothing checks online until you click below.'}
		</p>
	</div>
	<button
		class="choice"
		data-part="settings-switch switch"
		class:choice--active={automatic}
		data-state={automatic ? 'on' : 'off'}
		type="button"
		role="switch"
		aria-labelledby="{uid}-switch-1"
		aria-describedby="{uid}-switch-1-help"
		aria-checked={automatic}
		disabled={managed}
		onclick={() => setAutomaticUpdates(!automatic)}>{automatic ? 'On' : 'Off'}</button
	>
</div>
{#if managed}<ManagedNote text={managedNote(settings.managed)} />{/if}
{#if channelPin}
	<p class="hint" data-part="settings-hint hint">Your organisation keeps this computer on {channelPin}.x</p>
{/if}

<button class="choice" data-part="settings-button button" type="button" disabled={busy} onclick={checkForUpdates}>
	{checkLabel()}
</button>

{#if status?.detail}
	<p class="status" data-part="settings-status" class:status--ok={status.phase === 'up_to_date'} class:status--error={status.phase === 'error'} data-state={states({ ok: status.phase === 'up_to_date', error: status.phase === 'error' })}>
		{bannerText(status, null)}
		{#if status.latest}
			<span class="latest" data-part="settings-latest">Latest published: {status.latest}</span>
		{/if}
	</p>
{/if}

{#if status?.phase === 'ready' && status.can_apply}
	<button class="choice choice--active" data-part="settings-button button button-primary" type="button" onclick={status.waiting ? restartNow : restartToUpdate}>{actionLabel(status.waiting ? 'restart_now' : 'restart')}</button>
{/if}
{#if status?.phase === 'ready' && status.can_open_installer}
	<button class="choice choice--active" data-part="settings-button button button-primary" type="button" onclick={openUpdateInstaller}>Open installer</button>
{/if}
{#if status?.release_url && status.phase !== 'up_to_date' && status.phase !== 'idle'}
	<button class="choice" data-part="settings-button button" type="button" onclick={openReleasePage}>Open releases page</button>
{/if}
</SheetGroup>

<SheetGroup>
<UndoSpacePanel />
</SheetGroup>

<SheetGroup>
<SupportBundlePanel />
</SheetGroup>

<DataBackupPanel />

<style>
	.version {
		font-size: var(--text-lg);
		font-weight: 600;
		margin: 0 0 var(--space-3);
	}
	.hint {
		color: var(--color-ink-muted);
		font-size: var(--text-sm);
		line-height: 1.5;
		margin: var(--space-1) 0 0;
	}
	.row {
		display: flex;
		align-items: flex-start;
		justify-content: space-between;
		gap: var(--space-3);
		margin: var(--space-4) 0;
	}
	.title {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
		margin: 0;
	}
	.choice {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
		flex-shrink: 0;
	}
	.choice--active {
		color: var(--color-on-selected);
		background: var(--color-selected);
		border-color: var(--color-selected);
	}
	.choice:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}
	.status {
		margin: var(--space-3) 0 0;
		font-size: var(--text-sm);
		line-height: 1.5;
	}
	.status--ok {
		color: var(--color-ink-muted);
	}
	.status--error {
		color: var(--color-err);
	}
	.latest {
		display: block;
		margin-top: var(--space-2);
	}
	button.choice {
		margin-top: var(--space-3);
	}
	.row .choice {
		margin-top: 0;
	}
</style>
