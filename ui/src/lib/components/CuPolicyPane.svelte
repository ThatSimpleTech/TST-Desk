<script lang="ts">
	import { onMount } from 'svelte';
	import ConfirmButton from './ConfirmButton.svelte';
	// Computer-use policy (TD-4830). Mirrors Claude Desktop's Computer use
	// panel: master switch, background vs full control, unhide-on-finish,
	// denied apps, and the two macOS grants.
	import { settings, setCuPolicy } from '../settings.svelte.js';
	import { agentBrowserName, askCuPermissions, cuPermissions } from '../cu-permissions.svelte.js';
	import CuPermissionsPane from './CuPermissionsPane.svelte';
	import { states } from '../looks/parts';
	import SheetGroup from './SheetGroup.svelte';
	// Each switch is named by its title, not its On/Off text (TD-5412, A11Y-06).
	const uid = $props.id();

	// The grants and the browser as they are now, not as last explained (TD-5591).
	onMount(askCuPermissions);
	const browser = $derived(cuPermissions.agentBrowser);

	let draft = $state('');

	function addDenied(): void {
		const name = draft.trim();
		if (!name) return;
		if (settings.cuDeniedApps.some((item) => item.toLowerCase() === name.toLowerCase())) {
			draft = '';
			return;
		}
		setCuPolicy({ deniedApps: [...settings.cuDeniedApps, name] });
		draft = '';
	}

	function removeDenied(name: string): void {
		setCuPolicy({ deniedApps: settings.cuDeniedApps.filter((item) => item !== name) });
	}

	function grantLabel(ok: boolean, stale: boolean): string {
		if (ok) return 'Granted';
		if (stale) return 'Stale';
		return 'Not granted';
	}
</script>

<SheetGroup>
<div class="block" data-part="settings-block group-rows">
	<div class="head" data-part="settings-head group-title">
		<p class="title" data-part="settings-title title">Computer use</p>
		<span class="badge" data-part="settings-badge badge">Beta</span>
	</div>
	<p class="hint" data-part="settings-hint hint">Local desktop sessions only.</p>
	{#if settings.cuPolicyDamaged}
		<p class="damaged" data-part="settings-damaged error" role="alert">
			Computer use is off because its policy could not be read: {settings.cuPolicyDamaged}. Saving
			here creates a fresh policy.
		</p>
	{/if}
</div>

<div class="row" data-part="settings-row settings-tick">
	<div>
		<p class="title" data-part="settings-title title" id="{uid}-switch-1">Enable computer use</p>
		<p class="hint" data-part="settings-hint hint" id="{uid}-switch-1-help">Allow the agent to view and control desktop apps.</p>
	</div>
	<button
		class="choice"
		data-part="settings-switch switch"
		class:choice--active={settings.cuEnabled}
		data-state={settings.cuEnabled ? 'on' : 'off'}
		type="button"
		role="switch"
		aria-labelledby="{uid}-switch-1"
		aria-describedby="{uid}-switch-1-help"
		aria-checked={settings.cuEnabled}
		onclick={() => setCuPolicy({ enabled: !settings.cuEnabled })}
		>{settings.cuEnabled ? 'On' : 'Off'}</button
	>
</div>

<div class="row" data-part="settings-row settings-tick">
	<div>
		<p class="title" data-part="settings-title title" id="{uid}-switch-2">Restore hidden apps when done</p>
		<p class="hint" data-part="settings-hint hint" id="{uid}-switch-2-help">Unhide apps hidden during full-control tasks.</p>
	</div>
	<button
		class="choice"
		data-part="settings-switch switch"
		class:choice--active={settings.cuUnhideOnFinish}
		data-state={settings.cuUnhideOnFinish ? 'on' : 'off'}
		type="button"
		role="switch"
		aria-labelledby="{uid}-switch-2"
		aria-describedby="{uid}-switch-2-help"
		aria-checked={settings.cuUnhideOnFinish}
		onclick={() => setCuPolicy({ unhideOnFinish: !settings.cuUnhideOnFinish })}
		>{settings.cuUnhideOnFinish ? 'On' : 'Off'}</button
	>
</div>
</SheetGroup>

<SheetGroup>
<div class="mode" data-part="settings-mode group-rows">
	<div data-part="group-rows">
		<p class="title" data-part="settings-title title group-title">Control mode</p>
		<p class="hint" data-part="settings-hint hint">Background asks before taking your pointer; Full control acts directly.</p>
	</div>
	<div class="seg" data-part="settings-seg choices" role="radiogroup" aria-label="Computer-use mode">
		<button
			class="choice"
			data-part="settings-choice choice"
			class:choice--active={settings.cuMode === 'background'}
			data-state={settings.cuMode === 'background' ? 'active' : undefined}
			type="button"
			role="radio"
			aria-checked={settings.cuMode === 'background'}
			onclick={() => setCuPolicy({ mode: 'background' })}>Background</button
		>
		<button
			class="choice"
			data-part="settings-choice choice"
			class:choice--active={settings.cuMode === 'full_control'}
			data-state={settings.cuMode === 'full_control' ? 'active' : undefined}
			type="button"
			role="radio"
			aria-checked={settings.cuMode === 'full_control'}
			onclick={() => setCuPolicy({ mode: 'full_control' })}>Full control</button
		>
	</div>
</div>
</SheetGroup>

<SheetGroup>
<div class="denied" data-part="settings-denied group-rows">
	<p class="title" data-part="settings-title title group-title">Denied apps</p>
	<p class="hint" data-part="settings-hint hint">
		Blocked from agent input and blacked out in screenshots.
	</p>
	{#if settings.cuDeniedApps.length === 0}
		<p class="empty" data-part="settings-empty">No denied apps.</p>
	{:else}
		<ul class="list" data-part="settings-list list">
			{#each settings.cuDeniedApps as name (name)}
				<li>
					<span>{name}</span>
					<ConfirmButton
						label="Remove"
						buttonClass="link"
						question={`Let computer use reach ${name} again?`}
						ariaLabel={`Remove ${name} from the denied apps`}
						onconfirm={() => removeDenied(name)}
					/>
				</li>
			{/each}
		</ul>
	{/if}
	<form
		class="add"
		data-part="settings-add"
		onsubmit={(event) => {
			event.preventDefault();
			addDenied();
		}}
	>
		<input
			class="field"
			data-part="settings-input field"
			type="text"
			placeholder="App name or bundle id"
			bind:value={draft}
			aria-label="Denied app name"
		/>
		<button class="btn" data-part="settings-button button" type="submit">Add app</button>
	</form>
</div>
</SheetGroup>

{#if browser}
	<SheetGroup>
	<div class="grant" data-part="settings-grant">
		<div>
			<p class="title" data-part="settings-title title">Browser for the agent</p>
			<p class="hint" data-part="settings-hint hint">
				{browser.why || 'Checks the pages the agent builds, out of sight and with an empty profile.'}
			</p>
		</div>
		<span
			class="status"
			data-part="settings-status"
			class:status--ok={!browser.why}
			data-state={states({ ok: !browser.why })}
			>{browser.name ? agentBrowserName(browser) : 'None found'}</span
		>
	</div>
	</SheetGroup>
{/if}

<SheetGroup title="Permissions">
<div class="grant" data-part="settings-grant">
	<p class="title" data-part="settings-title title">Accessibility</p>
	<span
		class="status"
		data-part="settings-status"
		class:status--ok={cuPermissions.accessibility}
		class:status--stale={!cuPermissions.accessibility && cuPermissions.staleAccessibility}
		data-state={states({ ok: cuPermissions.accessibility, stale: !cuPermissions.accessibility && cuPermissions.staleAccessibility })}
		>{grantLabel(cuPermissions.accessibility, cuPermissions.staleAccessibility)}</span
	>
</div>
<div class="grant" data-part="settings-grant">
	<p class="title" data-part="settings-title title">Screen recording</p>
	<span
		class="status"
		data-part="settings-status"
		class:status--ok={cuPermissions.screenRecording}
		class:status--stale={!cuPermissions.screenRecording && cuPermissions.staleScreenRecording}
		data-state={states({ ok: cuPermissions.screenRecording, stale: !cuPermissions.screenRecording && cuPermissions.staleScreenRecording })}
		>{grantLabel(cuPermissions.screenRecording, cuPermissions.staleScreenRecording)}</span
	>
</div>
<CuPermissionsPane variant="settings" />
</SheetGroup>

<style>
	.block {
		margin-bottom: var(--space-4);
	}

	.head {
		display: flex;
		align-items: center;
		gap: var(--space-2);
	}

	.badge {
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: 0 var(--space-2);
	}

	.row,
	.mode,
	.denied,
	.grant {
		display: flex;
		align-items: flex-start;
		justify-content: space-between;
		gap: var(--space-3);
		margin-top: var(--space-4);
		padding-top: var(--space-4);
		border-top: 1px solid var(--color-hairline);
	}

	.denied,
	.mode {
		flex-direction: column;
	}

	.grant {
		align-items: center;
	}

	.title {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
		margin: 0;
	}

	.hint,
	.empty {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: var(--space-1) 0 0;
	}

	.seg {
		display: flex;
		gap: var(--space-2);
	}

	.choice {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.choice--active {
		color: var(--color-on-selected);
		background: var(--color-selected);
		border-color: var(--color-selected);
	}

	.list {
		list-style: none;
		margin: var(--space-2) 0 0;
		padding: 0;
		width: 100%;
	}

	.list li {
		display: flex;
		align-items: center;
		justify-content: space-between;
		font-size: var(--text-sm);
		padding: var(--space-1) 0;
	}

	.add {
		display: flex;
		gap: var(--space-2);
		width: 100%;
		margin-top: var(--space-2);
	}

	.field {
		flex: 1;
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-sunken);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-2);
	}

	.status {
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
	}

	/* The button of the other settings pages: without a background of its own
	   it wore the browser's grey, unreadable in dark mode (TD-5537). */
	.btn {
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.btn:hover {
		border-color: var(--color-control-hover);
	}

	.status--ok {
		color: var(--color-ok);
	}

	.status--stale {
		color: var(--color-warn, var(--color-err));
	}
	.damaged {
		margin: var(--space-2) 0 0;
		color: var(--color-warn, var(--color-err));
	}
</style>
