<script lang="ts">
	// TD-5419: under a control the organisation's policy file manages. The
	// words come from managed.ts (or the daemon's managed_note), so every
	// Settings page names the same file the same way.
	let { text }: { text: string } = $props();
</script>

{#if text}
	<p class="managed-note" data-part="settings-managed-note" data-managed-note>{text}</p>
{/if}

<style>
	.managed-note {
		margin: var(--space-2) 0;
		padding: var(--space-2) var(--space-3);
		border-radius: var(--radius-sm);
		background: var(--color-sunken);
		color: var(--color-ink-secondary);
		font-size: var(--text-xs);
		line-height: var(--leading-normal);
	}
</style>
