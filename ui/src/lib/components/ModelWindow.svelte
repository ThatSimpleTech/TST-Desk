<script lang="ts">
	// What Ollama says the new model holds (TD-5518). The engine asked and
	// wrote every word here; this only lays it out. A warning, never a lock:
	// the wizard's Continue stays.
	import type { TestedWindow } from '../protocol';

	let { window: held }: { window: TestedWindow } = $props();
</script>

{#if held.note}
	<p class="note" data-part="settings-note notice">{held.note}</p>
{/if}
{#if held.warning}
	<div class="warning" data-part="settings-warning notice" role="alert">
		<p class="headline" data-part="settings-headline title">{held.warning}</p>
		{#each held.fixes as fix (fix)}
			<p>{fix.text}</p>
			{#if fix.command}<code>{fix.command}</code>{/if}
		{/each}
	</div>
{/if}

<style>
	p {
		margin: 0;
		font-size: var(--text-xs);
		line-height: 1.5;
		color: var(--color-ink-secondary);
	}

	.note {
		color: var(--color-ink-muted);
	}

	.warning {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		padding: var(--space-3);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: color-mix(in srgb, var(--color-warn) 10%, transparent);
	}

	.headline {
		color: var(--color-warn);
	}

	code {
		padding: var(--space-2);
		border-radius: var(--radius-sm);
		background: var(--color-ground);
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		line-height: 1.5;
		color: var(--color-ink);
		white-space: pre-wrap;
		overflow-wrap: anywhere;
		user-select: all;
	}
</style>
