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
		setCoworker,
		setVoice,
		setRemoteAttach,
		rotateRemoteToken,
		loadRules,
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
	import SettingsBackground from './SettingsBackground.svelte';
	import CuPolicyPane from './CuPolicyPane.svelte';
	import SettingsJudgments from './SettingsJudgments.svelte';
	import PairedDevices from './PairedDevices.svelte';
	import PhonePermissions from './PhonePermissions.svelte';
	import { isGranted } from '../phone-permissions';
	import SettingsMachines from './SettingsMachines.svelte';
	import PairDeviceDialog from './PairDeviceDialog.svelte';
	import { openPairDialog } from '../pair-device.svelte.js';
	import Icon from './Icon.svelte';
	import ManagedNote from './ManagedNote.svelte';
	import { managedNote } from '../managed';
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
		role="dialog"
		tabindex="-1"
		aria-modal="true"
		aria-label="Settings"
		use:modal={{ onclose: closeSettings }}
		onclick={(e) => {
			if (e.target === e.currentTarget) closeSettings();
		}}
	>
		<div class="pane">
			<nav class="nav" aria-label="Settings sections">
				{#each SETTINGS_SECTIONS as name (name)}
					<button
						class="nav-item"
						class:nav-item--active={settings.section === name}
						type="button"
						aria-current={settings.section === name ? 'page' : undefined}
						onclick={() => pick(name)}>{SECTION_LABEL[name]}</button
					>
				{/each}
			</nav>

			<div class="main">
				<div class="head">
					<h1 class="title">{SECTION_LABEL[settings.section]}</h1>
					<button class="close" type="button" aria-label="Close" onclick={closeSettings}>
						<Icon name="x" size={14} />
					</button>
				</div>

				<div class="content">
				{#if settings.section === 'appearance'}
					<div class="group" role="radiogroup" aria-label="Theme">
						{#each THEMES as option (option)}
							<button
								class="choice"
								class:choice--active={settings.theme === option}
								type="button"
								role="radio"
								aria-checked={settings.theme === option}
								onclick={() => setTheme(option)}>{option}</button
							>
						{/each}
					</div>
					<p class="hint">
						{#if settings.theme === 'system'}
							System follows your OS appearance and changes with it.
						{:else if settings.theme === 'light'}
							Light uses the warm-paper palette regardless of the OS.
						{:else}
							Dark uses the warm-charcoal palette regardless of the OS.
						{/if}
					</p>
					<SettingsBackground />
					<div class="keep-running">
						<p class="keep-title" id="{uid}-switch-1">Keep running when the window closes</p>
						<button
							class="choice"
							class:choice--active={settings.coworkerEnabled}
							type="button"
							role="switch"
							aria-labelledby="{uid}-switch-1"
							aria-describedby="{uid}-switch-1-help"
							aria-checked={settings.coworkerEnabled}
							onclick={() => setCoworker(!settings.coworkerEnabled)}
							>{settings.coworkerEnabled ? 'On' : 'Off'}</button
						>
					</div>
					<p class="hint" id="{uid}-switch-1-help">Off restores close = shutdown. Quit always shuts down.</p>
					<div class="keep-running">
						<p class="keep-title" id="{uid}-switch-2">Hold-to-talk dictation</p>
						<button
							class="choice"
							class:choice--active={settings.voiceEnabled}
							type="button"
							role="switch"
							aria-labelledby="{uid}-switch-2"
							aria-describedby="{uid}-switch-2-help"
							aria-checked={settings.voiceEnabled}
							onclick={() => setVoice(!settings.voiceEnabled)}
							>{settings.voiceEnabled ? 'On' : 'Off'}</button
						>
					</div>
					<p class="hint" id="{uid}-switch-2-help">
						Off by default. No always-on mic. Hold the mic in the composer — OS dictation
						when the system has it, or your configured voice.base_url endpoint. Works
						with either engine; it only fills the draft.
					</p>
					<CuIndicatorToggles />
				{:else if settings.section === 'devices'}
					<div class="keep-running keep-running--first">
						<p class="keep-title" id="{uid}-switch-3">Allow remote attach</p>
						<button
							class="choice"
							class:choice--active={settings.remoteAttachEnabled}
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
					<p class="hint" id="{uid}-switch-3-help">
						{#if settings.remoteBind}
							Phones reach this computer over Tailscale at {settings.remoteBind}{settings.remotePort
								? `:${settings.remotePort}`
								: ''}. Off stops listening; paired phones stay paired and work again when
							it is back on.
						{:else}
							Off by default. Pairing a phone turns it on, on this computer's Tailscale
							address only.
						{/if}
					</p>
					{#if remoteManaged}<ManagedNote text={managedNote(settings.managed)} />{/if}
					<!-- TD-5015: a phone no longer gets the hub's device list, which
					     now names its computers' links too. -->
					{#if onComputer}
						<div class="keep-running">
							<p class="keep-title">Paired phones</p>
							<button class="choice" type="button" onclick={openPairDialog}>Pair a phone</button>
						</div>
						<PairedDevices canManage={onComputer} />
						<PhonePermissions />
					{/if}
					{#if !onComputer}
						<p class="hint">Pair or remove phones in Settings on the computer.</p>
						{#if settings.thisDeviceFullTrust}
							<!-- TD-5441: said on the device itself, not only on the computer. -->
							<p class="hint">
								The computer gave this device full trust: it can do what the computer's own
								window does, except give access (full trust, phone permissions, pairing). Only
								the computer can take it away.
							</p>
						{/if}
						<div class="keep-running">
							<p class="keep-title">This device</p>
							<button class="choice" type="button" onclick={() => forgetRemoteTarget()}
								>Forget this computer</button
							>
						</div>
						<p class="hint">
							{remoteAttach.durable
								? 'The address and key are saved on this device, encrypted. Forget clears them and disconnects.'
								: 'This tab keeps the key until it closes. Forget clears it now and disconnects.'}
						</p>
						{#if remoteAttach.storeNote !== null}
							<p class="hint" role="status">{remoteAttach.storeNote}</p>
						{/if}
					{/if}
					<button
						class="disclosure"
						type="button"
						aria-expanded={showLegacy}
						onclick={() => (showLegacy = !showLegacy)}>Older way: token</button
					>
					{#if showLegacy}
						<p class="hint">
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
							<div class="keep-running">
								<p class="keep-title">Phone token</p>
								<button class="choice" type="button" onclick={() => rotateRemoteToken()}
									>New token</button
								>
							</div>
							<p class="hint">
								A new token disconnects every phone that uses it. Paste the new remote-token
								file into each of those phones again. Paired phones keep their own keys.
							</p>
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
					{#if onComputer || settings.thisDeviceFullTrust}<TrustedFolders />{/if}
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
		inset: 0;
		z-index: var(--z-modal);
		display: grid;
		place-items: center;
		background: rgb(0 0 0 / 0.28);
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
		border-radius: var(--radius-full);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
		text-transform: capitalize;
	}

	.choice--active {
		color: var(--color-on-accent);
		background: var(--color-accent);
		border-color: var(--color-accent);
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
</style>
