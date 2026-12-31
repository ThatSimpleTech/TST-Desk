<script lang="ts">
	// Settings toggles for computer-use indicators (TD-3402).
	import { setCuIndicators, settings } from '../settings.svelte.js';
	// Each switch is named by its title, not its On/Off text (TD-5412, A11Y-06).
	const uid = $props.id();
</script>

<div class="group" data-part="settings-group group-rows">
	<div class="row" data-part="settings-row settings-tick">
		<p class="title" data-part="settings-title title" id="{uid}-switch-1">Computer-use glow</p>
		<button
			class="choice"
			data-part="settings-switch switch"
			class:choice--active={settings.cuGlow}
			data-state={settings.cuGlow ? 'on' : 'off'}
			type="button"
			role="switch"
			aria-labelledby="{uid}-switch-1"
			aria-describedby="{uid}-switch-3-help"
			aria-checked={settings.cuGlow}
			onclick={() => setCuIndicators({ glow: !settings.cuGlow })}
			>{settings.cuGlow ? 'On' : 'Off'}</button
		>
	</div>
	<div class="row" data-part="settings-row settings-tick">
		<p class="title" data-part="settings-title title" id="{uid}-switch-2">Agent cursor</p>
		<button
			class="choice"
			data-part="settings-switch switch"
			class:choice--active={settings.cuAgentCursor}
			data-state={settings.cuAgentCursor ? 'on' : 'off'}
			type="button"
			role="switch"
			aria-labelledby="{uid}-switch-2"
			aria-describedby="{uid}-switch-3-help"
			aria-checked={settings.cuAgentCursor}
			onclick={() => setCuIndicators({ agentCursor: !settings.cuAgentCursor })}
			>{settings.cuAgentCursor ? 'On' : 'Off'}</button
		>
	</div>
	<div class="row" data-part="settings-row settings-tick">
		<p class="title" data-part="settings-title title" id="{uid}-switch-3">Show border on real display</p>
		<button
			class="choice"
			data-part="settings-switch switch"
			class:choice--active={settings.cuShowOnRealDisplay}
			data-state={settings.cuShowOnRealDisplay ? 'on' : 'off'}
			type="button"
			role="switch"
			aria-labelledby="{uid}-switch-3"
			aria-describedby="{uid}-switch-3-help"
			aria-checked={settings.cuShowOnRealDisplay}
			onclick={() => setCuIndicators({ showOnRealDisplay: !settings.cuShowOnRealDisplay })}
			>{settings.cuShowOnRealDisplay ? 'On' : 'Off'}</button
		>
	</div>
	<p class="hint" data-part="settings-hint hint" id="{uid}-switch-3-help">
		Visual overlays during computer-use turns. Real-display border applies on next restart.
	</p>
</div>

<style>
	.group {
		margin-top: var(--space-4);
		padding-top: var(--space-4);
		border-top: 1px solid var(--color-hairline);
	}

	.row {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
		margin-top: var(--space-3);
	}

	.row:first-child {
		margin-top: 0;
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
</style>
