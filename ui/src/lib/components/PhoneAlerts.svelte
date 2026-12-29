<script lang="ts">
	// The switch "Alerts from this computer" in the phone app (TD-5599). The
	// app has the connection and Android's answers; this shows both. Without
	// the app around the page there is nothing here.
	import { onMount } from 'svelte';
	import { followPhoneAlerts, type PhoneAlerts, type PhoneAlertsWish } from '../phone-alerts.js';

	const uid = $props.id();
	let alerts = $state<PhoneAlerts | null>(null);
	let want: (wish: PhoneAlertsWish) => void = () => {};

	onMount(() => {
		const app = followPhoneAlerts((now) => (alerts = now));
		if (app === null) return;
		want = app.want;
		return app.stop;
	});
</script>

{#if alerts !== null}
	<div class="row" data-part="settings-row settings-tick">
		<p class="title" data-part="settings-title title" id="{uid}-title">Alerts from this computer</p>
		<button
			class="choice"
			data-part="settings-switch switch"
			class:choice--active={alerts.on}
			data-state={alerts.on ? 'on' : 'off'}
			type="button"
			role="switch"
			aria-labelledby="{uid}-title"
			aria-describedby="{uid}-help"
			aria-checked={alerts.on}
			onclick={() => want(alerts?.on ? 'off' : 'on')}>{alerts.on ? 'On' : 'Off'}</button
		>
	</div>
	<p class="hint" data-part="settings-hint hint" id="{uid}-help" role="status">
		{#if alerts.on}
			{alerts.line}
		{:else}
			This phone rings when an agent needs you, and you can answer right there. The alerts come straight from the
			computer, not through Google.
		{/if}
	</p>
	{#if alerts.on && !alerts.notices}
		<button class="link" data-part="settings-link link-button" type="button" onclick={() => want('notices')}
			>Allow notices</button
		>
	{:else if alerts.on && !alerts.background}
		<p class="hint" data-part="settings-hint hint">Alerts can come late while the phone sleeps.</p>
		<button class="link" data-part="settings-link link-button" type="button" onclick={() => want('background')}
			>Allow running in the background</button
		>
	{/if}
{/if}

<style>
	.row {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
		margin-top: var(--space-4);
		padding-top: var(--space-4);
		border-top: 1px solid var(--color-hairline);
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

	.link {
		margin-top: var(--space-2);
		padding: 0;
		font-size: var(--text-sm);
		color: var(--color-link);
		background: transparent;
		border: 0;
		text-decoration: underline;
		cursor: pointer;
	}
</style>
