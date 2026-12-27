<script lang="ts">
	// TD-5419: a run of controls the organisation's policy file holds. One
	// fieldset disables every button, input and select in it at once, so a
	// control added later is held too.
	import type { Snippet } from 'svelte';

	let { held, children }: { held: boolean; children: Snippet } = $props();
</script>

<fieldset class="managed-scope" data-part="settings-managed-scope group-rows" disabled={held}>{@render children()}</fieldset>

<style>
	.managed-scope {
		border: 0;
		margin: 0;
		padding: 0;
		min-width: 0;
	}
</style>
