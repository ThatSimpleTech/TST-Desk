<script lang="ts">
	// Why a field was refused, under that field (TD-5537). Outside the field's
	// <label>, or the words would become part of its name. `refusedAttrs` ties
	// the field to `id`.
	let { id, words }: { id: string; words: string | undefined } = $props();
</script>

{#if words !== undefined}
	<p class="field-error" data-part="field-error error" {id} role="alert">{words}</p>
{/if}

<style>
	/* A form that spaces its rows with a gap pulls the words up to the field
	   with --field-error-gap. */
	.field-error {
		margin: var(--field-error-gap, var(--space-1)) 0 0;
		font-size: var(--text-sm);
		color: var(--color-err);
		overflow-wrap: anywhere;
		white-space: pre-wrap;
	}
</style>
