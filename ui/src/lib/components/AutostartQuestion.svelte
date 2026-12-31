<script lang="ts">
	// Asked once, when the setup is done (TD-5603). Settings → Appearance has
	// the switch for later.
	import { autostart, setAutostart } from '../autostart.svelte';
	import { onboarding } from '../onboarding.svelte.js';

	const visible = $derived(
		autostart.state !== null &&
			autostart.state.available &&
			!autostart.state.asked &&
			// The engine has said what is set up, and there is a model.
			onboarding.presets.length > 0 &&
			onboarding.hasModel &&
			!onboarding.open,
	);
</script>

{#if visible}
	<!-- The strip of the update card, which goes first. -->
	<div class="update" data-part="update card" role="status">
		<div class="text" data-part="update-text">
			<span class="title" data-part="update-title title">Start TST Desk with the computer?</span>
			<span class="body" data-part="update-body">
				{autostart.refused || 'It starts without a window, and your scheduled jobs run.'}
			</span>
		</div>
		<div class="actions" data-part="update-actions actions">
			<button class="go" data-part="update-go button button-primary" type="button" onclick={() => setAutostart(true)}>Start with the computer</button>
			<button class="later" data-part="update-later button" type="button" onclick={() => setAutostart(false)}>No</button>
		</div>
	</div>
{/if}

<style>
	.update {
		display: flex;
		align-items: flex-start;
		justify-content: space-between;
		gap: var(--space-4);
		flex-shrink: 0;
		padding: var(--space-3) var(--space-6);
		background: var(--color-sunken);
		border-bottom: var(--border-width) solid var(--color-hairline);
		border-left: 3px solid var(--color-ask);
	}

	.text {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		min-width: 0;
	}

	.title {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
	}

	.body {
		font-size: var(--text-sm);
		line-height: 1.45;
		color: var(--color-ink-muted);
	}

	.actions {
		display: flex;
		gap: var(--space-2);
		flex-shrink: 0;
	}

	.go,
	.later {
		font-size: var(--text-sm);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.go {
		color: var(--color-on-primary);
		background: var(--color-primary);
		border: 1px solid var(--color-primary);
	}

	.later {
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
	}
</style>
