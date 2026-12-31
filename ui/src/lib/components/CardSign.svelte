<script lang="ts">
	// The sign of a card that wants a person (TD-5567). Retro draws one at the
	// left of its message box, large: a question, a word of information, a
	// warning, a failure, a wait. In Modern every such card is a plain sheet, so
	// a small mark before the title (`icon`, where the card has none of its own)
	// says that it waits. Classic says it with the card's edge and draws nothing.
	// It repeats the title, so it is hidden from a screen reader.
	import Icon from './Icon.svelte';
	import type { IconName } from '../icons';
	import { look } from '../looks/store.svelte.js';
	import { RETRO_SIGNS, type RetroSignName } from '../looks/retro-icons';

	let { name, icon }: { name: RetroSignName; icon?: IconName } = $props();

	const sign = $derived(RETRO_SIGNS[name]);
</script>

{#if look.current === 'retro'}
<span data-part="card-sign" aria-hidden="true">
	<svg viewBox="0 0 {sign.width} {sign.height}" width={sign.width} height={sign.height} shape-rendering="crispEdges">
		{#each sign.inks as { ink, d } (ink)}<path class={ink} {d} />{/each}
	</svg>
</span>
{:else if look.current === 'modern' && icon !== undefined}
<span data-part="card-sign" aria-hidden="true"><Icon name={icon} size={16} /></span>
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
