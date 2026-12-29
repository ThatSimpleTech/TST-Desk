<script lang="ts">
	// Settings → Appearance → Options: start with the computer, and end
	// everything (TD-5603). Both are the host's.
	import { autostart, setAutostart, stopEverything } from '../autostart.svelte';
	import FieldError from './FieldError.svelte';

	const uid = $props.id();
	const on = $derived(autostart.state?.enabled ?? false);
	const refused = $derived(autostart.refused || undefined);
</script>

{#if autostart.state?.available}
	<div class="row" data-part="settings-row settings-tick">
		<p class="title" data-part="settings-title title" id="{uid}-title">Start with the computer</p>
		<button
			class="choice"
			data-part="settings-switch switch"
			class:choice--active={on}
			data-state={on ? 'on' : 'off'}
			type="button"
			role="switch"
			aria-labelledby="{uid}-title"
			aria-describedby="{uid}-help{refused === undefined ? '' : ` ${uid}-refused`}"
			aria-checked={on}
			onclick={() => setAutostart(!on)}>{on ? 'On' : 'Off'}</button
		>
	</div>
	<FieldError id="{uid}-refused" words={refused} />
	<p class="hint" data-part="settings-hint hint" id="{uid}-help">It starts without a window, and your scheduled jobs run.</p>
{/if}
<button class="choice stop" data-part="settings-button button" type="button" onclick={stopEverything}>Stop everything and quit</button>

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

	.stop {
		margin-top: var(--space-4);
	}

	.hint {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: var(--space-3) 0 0;
	}
</style>
