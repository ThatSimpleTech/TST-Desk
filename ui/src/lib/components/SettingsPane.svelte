<script lang="ts">
	import { modal } from '../modal';
	// Settings pane (TD-1703): left-nav sections over the settings store.
	// The gear opens this; the wizard stays for first run only.
	//
	// Presentational — every value comes from the store, which gets it from
	// the daemon. The key section drives TD-1102's onboarding flows rather
	// than repeating them: one code path for a credential, not two.
	import {
		settings,
		closeSettings,
		setSection,
		setTheme,
		setAwakeOnBattery,
		setCoworker,
		setRemoteAttach,
		rotateRemoteToken,
		loadRules,
		SETTINGS_GROUP_STARTS,
		SETTINGS_SECTIONS,
		THEMES,
		type SettingsSection,
	} from '../settings.svelte.js';
	import { session } from '../session-status.svelte.js';
	import { forgetRemoteTarget, remoteAttach } from '../connection-status.svelte.js';
	import { isTauri } from '../open-file';
	import PolicyRuleList from './PolicyRuleList.svelte';
	import TrustedFolders from './TrustedFolders.svelte';
	import SettingsKeys from './SettingsKeys.svelte';
	import SettingsEmail from './SettingsEmail.svelte';
	import SettingsGithub from './SettingsGithub.svelte';
	import SettingsEngine from './SettingsEngine.svelte';
	import SettingsMcp from './SettingsMcp.svelte';
	import SettingsBudget from './SettingsBudget.svelte';
	import SettingsAudit from './SettingsAudit.svelte';
	import SettingsModels from './SettingsModels.svelte';
	import SettingsAbout from './SettingsAbout.svelte';
	import SettingsConfig from './SettingsConfig.svelte';
	import CuIndicatorToggles from './CuIndicatorToggles.svelte';
	import DictationSwitch from './DictationSwitch.svelte';
	import SettingsBackground from './SettingsBackground.svelte';
	import StartAndStop from './StartAndStop.svelte';
	import SettingsLook from './SettingsLook.svelte';
	import ClosedSpaceSettings from './ClosedSpaceSettings.svelte';
	import CuPolicyPane from './CuPolicyPane.svelte';
	import SettingsBrowserLogins from './SettingsBrowserLogins.svelte';
	import SettingsJudgments from './SettingsJudgments.svelte';
	import PairedDevices from './PairedDevices.svelte';
	import PhoneAlerts from './PhoneAlerts.svelte';
	import PhonePermissions from './PhonePermissions.svelte';
	import { isGranted } from '../phone-permissions';
	import SettingsMachines from './SettingsMachines.svelte';
	import PairDeviceDialog from './PairDeviceDialog.svelte';
	import { openPairDialog } from '../pair-device.svelte.js';
	import Icon from './Icon.svelte';
	import ManagedNote from './ManagedNote.svelte';
	import { managedNote } from '../managed';
	import { look } from '../looks/store.svelte.js';
	import SheetGroup from './SheetGroup.svelte';
	// Each switch is named by its title, not its On/Off text (TD-5412, A11Y-06).
	const uid = $props.id();

	// TD-5014: only the computer itself may pair or remove; the daemon refuses
	// both from a phone, so a phone viewing Settings gets the list only.
	const onComputer = isTauri();
	// TD-5279: off the computer the MCP page is read-only unless the computer
	// switched it on for phones. setup_state arrives again when that changes.
	// TD-5441: a device the computer gave full trust needs no permission.
	function phoneMay(capability: string): boolean {
		if (settings.thisDeviceFullTrust) return true;
		return isGranted(settings.phonePermissions, capability, Date.now());
	}
	let phoneMayManageMcp = $derived(phoneMay('mcp_servers'));
	let showLegacy = $state(false);
	// TD-5419: a pinned bind or a broken policy file decides remote attach;
	// turning it off is never refused, so only On is held.
	// The daemon says whether the policy keeps remote attach off; a pin to
	// an address leaves the switch to the person (TD-5419).
	let remoteManaged = $derived(settings.managed?.remote_attach_off === true);

	const SECTION_LABEL: Record<SettingsSection, string> = {
		appearance: 'Appearance',
		devices: 'Phones and devices',
		machines: 'Computers',
		computer: 'Computer use',
		browser: 'Browser logins',
		engine: 'Engine',
		model: 'Model',
		budget: 'Budget',
		audit: 'Audit',
		policy: 'Policy',
		mcp: 'MCP servers',
		key: 'API keys',
		email: 'Email',
		github: 'GitHub',
		config: 'Configuration',
		about: 'About',
	};

	function pick(next: SettingsSection): void {
		setSection(next);
		// Rules are per-workspace, so they are fetched on entry rather than
		// held across workspace switches.
		if (next === 'policy') loadRules(session.sessionId);
	}
</script>

{#if settings.open}
	<!-- svelte-ignore a11y_click_events_have_key_events -->
	<div
		class="overlay"
		data-part="settings-overlay overlay"
		role="dialog"
		tabindex="-1"
		aria-modal="true"
		aria-label="Settings"
		use:modal={{ onclose: closeSettings }}
		onclick={(e) => {
			if (e.target === e.currentTarget) closeSettings();
		}}
	>
		<div class="pane" data-part="settings dialog">
			<nav class="nav" data-part="settings-nav" aria-label="Settings sections">
				{#each SETTINGS_SECTIONS as name (name)}
					<button
						class="nav-item"
						data-part={SETTINGS_GROUP_STARTS.includes(name) ? 'settings-nav-item settings-nav-group row-button' : 'settings-nav-item row-button'}
						class:nav-item--active={settings.section === name}
						data-state={settings.section === name ? 'active' : undefined}
						type="button"
						aria-current={settings.section === name ? 'page' : undefined}
						onclick={() => pick(name)}>{SECTION_LABEL[name]}</button
					>
				{/each}
			</nav>

			<div class="main" data-part="settings-main">
				<div class="head" data-part="settings-head dialog-head">
					<h1 class="title" data-part="settings-page-title dialog-title title">{SECTION_LABEL[settings.section]}</h1>
					<!-- TD-5535: on a phone this takes the menu's and the title's place. -->
					<select
						class="page"
						data-part="settings-page-picker field"
						aria-label="Settings page"
						value={settings.section}
						onchange={(e) => pick(e.currentTarget.value as SettingsSection)}
					>
						{#each SETTINGS_SECTIONS as name (name)}
							<option value={name}>{SECTION_LABEL[name]}</option>
						{/each}
					</select>
					<button class="close" data-part="settings-close icon-button" type="button" aria-label="Close" onclick={closeSettings}>
						<Icon name="x" size={14} />
					</button>
				</div>

				<div class="content" data-part="settings-content" data-page={settings.section}>
				{#if settings.section === 'appearance'}
					<SettingsLook />
					<SheetGroup>
					<div class="keep-running" data-part="settings-block group-rows">
						<p class="keep-title" data-part="settings-title title group-title">Theme</p>
						<div class="group" data-part="settings-choices choices" role="radiogroup" aria-label="Theme">
							{#each THEMES as option (option)}
								<button
									class="choice"
									data-part="settings-choice choice"
									class:choice--active={settings.theme === option}
									data-state={settings.theme === option ? 'active' : undefined}
									type="button"
									role="radio"
									aria-checked={settings.theme === option}
									onclick={() => setTheme(option)}>{option}</button
								>
							{/each}
						</div>
					</div>
					</SheetGroup>
					<SheetGroup>
					<SettingsBackground />
					</SheetGroup>
					<SheetGroup title="Options">
					<div class="keep-running" data-part="settings-block settings-tick">
						<p class="keep-title" data-part="settings-title title" id="{uid}-switch-1">Keep running in background</p>
						<button
							class="choice"
							data-part="settings-switch switch"
							class:choice--active={settings.coworkerEnabled}
							data-state={settings.coworkerEnabled ? 'on' : 'off'}
							type="button"
							role="switch"
							aria-labelledby="{uid}-switch-1"
							aria-describedby="{uid}-switch-1-help"
							aria-checked={settings.coworkerEnabled}
							onclick={() => setCoworker(!settings.coworkerEnabled)}
							>{settings.coworkerEnabled ? 'On' : 'Off'}</button
						>
					</div>
					<p class="hint" data-part="settings-hint hint" id="{uid}-switch-1-help">Stay running when the window closes. Quit ends TST Desk, and asks first while agents work.</p>
					{#if settings.awakeOnBattery !== null}
						<div class="keep-running" data-part="settings-block settings-tick">
							<p class="keep-title" data-part="settings-title title" id="{uid}-switch-awake">Keep the computer awake on battery too</p>
							<button
								class="choice"
								data-part="settings-switch switch"
								class:choice--active={settings.awakeOnBattery}
								data-state={settings.awakeOnBattery ? 'on' : 'off'}
								type="button"
								role="switch"
								aria-labelledby="{uid}-switch-awake"
								aria-describedby="{uid}-switch-awake-help"
								aria-checked={settings.awakeOnBattery}
								onclick={() => setAwakeOnBattery(!settings.awakeOnBattery)}
								>{settings.awakeOnBattery ? 'On' : 'Off'}</button
							>
						</div>
						<p class="hint" data-part="settings-hint hint" id="{uid}-switch-awake-help">
							While an agent works, or a server it left running, the computer does not go to sleep by itself. Off means only while it is plugged in.
						</p>
					{/if}
					{#if onComputer}<StartAndStop />{/if}
					<DictationSwitch />
					</SheetGroup>
					<SheetGroup title="Computer use">
					<CuIndicatorToggles />
					</SheetGroup>
				{:else if settings.section === 'devices'}
					<div class="keep-running keep-running--first" data-part="settings-block settings-tick">
						<p class="keep-title" data-part="settings-title title" id="{uid}-switch-3">Allow remote attach</p>
						<button
							class="choice"
							data-part="settings-switch switch"
							class:choice--active={settings.remoteAttachEnabled}
							data-state={settings.remoteAttachEnabled ? 'on' : 'off'}
							type="button"
							role="switch"
							aria-labelledby="{uid}-switch-3"
							aria-describedby="{uid}-switch-3-help"
							aria-checked={settings.remoteAttachEnabled}
							disabled={remoteManaged && !settings.remoteAttachEnabled}
							onclick={() => setRemoteAttach(!settings.remoteAttachEnabled)}
							>{settings.remoteAttachEnabled ? 'On' : 'Off'}</button
						>
					</div>
					<p class="hint" data-part="settings-hint hint" id="{uid}-switch-3-help">
						{#if settings.remoteBind}
							Listening at {settings.remoteBind}{settings.remotePort ? `:${settings.remotePort}` : ''}.
						{:else}
							Allow paired phones and devices to connect over Tailscale or LAN.
						{/if}
					</p>
					{#if remoteManaged}<ManagedNote text={managedNote(settings.managed)} />{/if}
					<!-- TD-5015: a phone no longer gets the hub's device list, which
					     now names its computers' links too. -->
					{#if onComputer}
						{#snippet pairButton()}
							<button class="choice" data-part="settings-button button" type="button" onclick={openPairDialog}>Pair a phone</button>
						{/snippet}
						<SheetGroup>
						<div class="keep-running" data-part="settings-block group-rows">
							<p class="keep-title" data-part="settings-title title group-title">Paired phones</p>
							{#if look.current !== 'retro'}{@render pairButton()}{/if}
						</div>
						<PairedDevices canManage={onComputer} />
						{#if look.current === 'retro'}<div data-part="settings-actions actions">{@render pairButton()}</div>{/if}
						</SheetGroup>
						<SheetGroup>
						<PhonePermissions />
						</SheetGroup>
					{/if}
					{#if !onComputer}
						<p class="hint" data-part="settings-hint hint">Manage paired devices from Settings on the computer.</p>
						{#if settings.thisDeviceFullTrust}
							<p class="hint" data-part="settings-hint hint">This device has full trust on the paired computer.</p>
						{/if}
						<SheetGroup>
						<div class="keep-running" data-part="settings-block group-rows">
							<p class="keep-title" data-part="settings-title title group-title">This device</p>
							<button class="choice" data-part="settings-button button" type="button" onclick={() => forgetRemoteTarget()}
								>Forget this computer</button
							>
						</div>
						<p class="hint" data-part="settings-hint hint">
							{remoteAttach.durable
								? 'Clears the saved encrypted key and disconnects.'
								: 'Clears this tab’s key and disconnects.'}
						</p>
						{#if remoteAttach.storeNote !== null}
							<p class="hint" data-part="settings-hint hint" role="status">{remoteAttach.storeNote}</p>
						{/if}
						<PhoneAlerts />
						</SheetGroup>
					{/if}
					<button
						class="disclosure"
						data-part="settings-disclosure link-button"
						type="button"
						aria-expanded={showLegacy}
						onclick={() => (showLegacy = !showLegacy)}>Older way: token</button
					>
					{#if showLegacy}
						<p class="hint" data-part="settings-hint hint">
							{#if settings.remoteBind}
								Phone address: ws://{settings.remoteBind}{settings.remotePort
									? `:${settings.remotePort}`
									: ''}. It and the phone token stay the same across restarts. Off unbinds
								that address, deletes the token, and leaves 127.0.0.1.
							{:else}
								On binds the Tailscale address; the port-file token stays local.
							{/if}
						</p>
						{#if settings.remoteBind}
							<SheetGroup>
							<div class="keep-running" data-part="settings-block group-rows">
								<p class="keep-title" data-part="settings-title title group-title">Phone token</p>
								<button class="choice" data-part="settings-button button" type="button" onclick={() => rotateRemoteToken()}
									>New token</button
								>
							</div>
							<p class="hint" data-part="settings-hint hint">
								A new token disconnects every phone that uses it. Paste the new remote-token
								file into each of those phones again. Paired phones keep their own keys.
							</p>
							</SheetGroup>
						{/if}
					{/if}
					{#if onComputer}
						<PairDeviceDialog />
					{/if}
				{:else if settings.section === 'machines'}
					<SettingsMachines />
				{:else if settings.section === 'computer'}
					<CuPolicyPane />
					<SettingsJudgments />
				{:else if settings.section === 'browser'}
					<SettingsBrowserLogins canManage={onComputer} />
				{:else if settings.section === 'engine'}
					<SettingsEngine />
				{:else if settings.section === 'model'}
					<SettingsModels />
				{:else if settings.section === 'budget'}
					<SettingsBudget />
				{:else if settings.section === 'audit'}
					<SettingsAudit />
				{:else if settings.section === 'policy'}
					<PolicyRuleList
						sessionId={session.sessionId}
						canSkipAll={onComputer || phoneMay('approval_switches')}
					/>
					{#if settings.closedSpace !== null && (onComputer || settings.thisDeviceFullTrust)}
						<SheetGroup><ClosedSpaceSettings /></SheetGroup>
					{/if}
					{#if onComputer || settings.thisDeviceFullTrust}<SheetGroup><TrustedFolders /></SheetGroup>{/if}
				{:else if settings.section === 'mcp'}
					<SettingsMcp canManage={onComputer || phoneMayManageMcp} />
				{:else if settings.section === 'email'}
					<SettingsEmail />
				{:else if settings.section === 'github'}
					<SettingsGithub />
				{:else if settings.section === 'config'}
					<SettingsConfig />
				{:else if settings.section === 'about'}
					<SettingsAbout />
				{:else}
					<SettingsKeys />
				{/if}
				</div>
			</div>
		</div>
	</div>
{/if}

<style>
	.overlay {
		position: fixed;
		inset: var(--notice-clear) 0 var(--stop-clear);
		z-index: var(--z-modal);
		display: grid;
		place-items: center;
		background: var(--color-scrim);
	}

	.pane {
		display: flex;
		flex-direction: row;
		align-items: stretch;
		width: min(46rem, 92vw);
		max-height: 80vh;
		background: var(--color-lifted);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-lg);
		box-shadow: var(--shadow-lg);
		overflow: hidden;
	}

	.nav {
		display: flex;
		flex-direction: column;
		flex: 0 0 10rem;
		gap: 2px;
		padding: var(--space-3);
		background: var(--color-sunken);
		border-right: 1px solid var(--color-hairline);
		min-height: 0;
		overflow-y: auto;
	}

	.nav-item {
		text-align: left;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 0;
		border-radius: var(--radius-sm);
		padding: var(--space-2);
		cursor: pointer;
	}

	.nav-item:hover {
		background: var(--color-lifted);
	}

	.nav-item--active {
		color: var(--color-ink);
		background: var(--color-lifted);
		font-weight: var(--weight-medium);
	}

	.main {
		flex: 1 1 auto;
		min-width: 0;
		min-height: 0;
		display: flex;
		flex-direction: column;
		padding: var(--space-4);
	}

	.content {
		flex: 1 1 auto;
		min-height: 0;
		overflow-y: auto;
		overscroll-behavior: contain;
		/* Room for the ring around a focused field, which the scroller cuts. */
		margin-inline: calc(-1 * var(--space-1));
		padding-inline: var(--space-1);
	}

	.head {
		display: flex;
		flex: 0 0 auto;
		align-items: center;
		justify-content: space-between;
		margin-bottom: var(--space-3);
	}

	.title {
		font-size: var(--text-lg);
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
		margin: 0;
	}

	.page {
		display: none;
	}

	.close {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		min-width: 24px;
		min-height: 24px;
		background: transparent;
		border: 0;
		color: var(--color-ink-muted);
		cursor: pointer;
		padding: var(--space-2);
		border-radius: var(--radius-sm);
	}

	.close:hover {
		color: var(--color-ink);
		background: var(--color-sunken);
	}

	.group {
		display: inline-flex;
		gap: var(--space-1);
	}

	.choice {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
		text-transform: capitalize;
	}

	.choice--active {
		color: var(--color-on-selected);
		background: var(--color-selected);
		border-color: var(--color-selected);
	}

	.hint {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: var(--space-3) 0 0;
	}

	.keep-running {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
		margin-top: var(--space-4);
		padding-top: var(--space-4);
		border-top: 1px solid var(--color-hairline);
	}

	.keep-title {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
		margin: 0;
	}

	.keep-running--first {
		margin-top: 0;
		padding-top: 0;
		border-top: 0;
	}

	.disclosure {
		display: block;
		margin-top: var(--space-4);
		padding: 0;
		background: transparent;
		border: 0;
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		cursor: pointer;
	}

	/* One column on a phone: the page's name is the menu, Close stays beside
	   it, and rows wrap when the text is large (TD-5535). */
	@media (max-width: 639px), (pointer: coarse) and (max-device-height: 499px) {
		.overlay {
			place-items: stretch;
		}

		.pane {
			width: 100%;
			max-height: none;
			border: 0;
			border-radius: 0;
		}

		.nav {
			display: none;
		}

		.head {
			gap: var(--space-3);
		}

		.title {
			position: absolute;
			width: 1px;
			height: 1px;
			overflow: hidden;
			clip-path: inset(50%);
		}

		.page {
			display: block;
			flex: 1 1 auto;
			min-width: 0;
			min-height: 44px;
			padding: var(--space-1) var(--space-3);
			font-size: var(--text-base);
			font-weight: var(--weight-medium);
			color: var(--color-ink);
			background: var(--color-sunken);
			border: 1px solid var(--color-hairline);
			border-radius: var(--radius-md);
		}

		.close {
			flex: 0 0 auto;
			min-width: 44px;
			min-height: 44px;
		}

		.group,
		.keep-running,
		.content :global(:is(.row, .line, .field, .seg, .actions)) {
			flex-wrap: wrap;
		}

		.content :global(input) {
			min-width: 0;
			max-width: 100%;
		}
	}
</style>
