<script lang="ts">
	// The sign at the left of a message box: a question, a word of information,
	// a warning, a failure, a wait (TD-5567). Only the Retro look has one, so in
	// every other look this is nothing at all. It repeats what the box's title
	// says, so it is hidden from a screen reader.
	import { look } from '../looks/store.svelte.js';
	import { RETRO_SIGNS, type RetroSignName } from '../looks/retro-icons';

	let { name }: { name: RetroSignName } = $props();

	const sign = $derived(RETRO_SIGNS[name]);
</script>

{#if look.current === 'retro'}
<span data-part="card-sign" aria-hidden="true">
	<svg viewBox="0 0 {sign.width} {sign.height}" width={sign.width} height={sign.height} shape-rendering="crispEdges">
		{#each sign.inks as { ink, d } (ink)}<path class={ink} {d} />{/each}
	</svg>
</span>
{/if}

<style>
	.line { fill: currentColor; }
	.paper { fill: var(--retro-icon-paper); }
	.bright { fill: var(--retro-icon-bright); }
	.shade { fill: var(--retro-icon-shade); }
	.mark { fill: var(--retro-icon-mark); }
	.alarm { fill: var(--retro-icon-alarm); }
	.cross { fill: var(--retro-icon-cross); }
</style>
