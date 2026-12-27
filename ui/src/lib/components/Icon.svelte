<script lang="ts">
	// The one icon renderer (TD-1608). Glyphs come from the shared map in
	// ../icons.ts — never paste SVG at a call site. Stroke inherits
	// currentColor, so an icon always matches the text it sits beside;
	// default size is sized-to-text (1em), override with `size` in px.
	// `filled` is reserved for active states.
	//
	// In the Retro look the same names are dot drawings (TD-5567,
	// looks/retro-icons.ts), shown dot for pixel at the size they were drawn.
	import { ICONS, type IconName } from '../icons';
	import { look } from '../looks/store.svelte.js';
	import { RETRO_ICONS } from '../looks/retro-icons';

	let {
		name,
		size,
		filled = false,
	}: {
		name: IconName;
		/** Rendered edge in px; defaults to 1em (sized to surrounding text). */
		size?: number;
		filled?: boolean;
	} = $props();

	const dots = $derived(look.current === 'retro' ? RETRO_ICONS[name] : undefined);
</script>

{#if dots !== undefined}
<svg
	class="icon"
	data-part="pixel-icon"
	viewBox="0 0 {dots.width} {dots.height}"
	width={dots.width}
	height={dots.height}
	shape-rendering="crispEdges"
	aria-hidden="true"
>
	{#each dots.inks as { ink, d } (ink)}<path class={filled && ink === 'paper' ? 'bright' : ink} {d} />{/each}
</svg>
{:else}
<svg
	class="icon"
	viewBox="0 0 24 24"
	width={size ?? '1em'}
	height={size ?? '1em'}
	fill={filled ? 'currentColor' : 'none'}
	stroke="currentColor"
	stroke-width="1.5"
	stroke-linecap="round"
	stroke-linejoin="round"
	aria-hidden="true"
>
	<!-- Glyphs are static constants from ../icons.ts — never user input. -->
	{@html ICONS[name]}
</svg>
{/if}

<style>
	.icon {
		display: inline-block;
		vertical-align: -0.125em;
		flex-shrink: 0;
	}

	.line { fill: currentColor; }
	.paper { fill: var(--retro-icon-paper); }
	.bright { fill: var(--retro-icon-bright); }
	.shade { fill: var(--retro-icon-shade); }
</style>
