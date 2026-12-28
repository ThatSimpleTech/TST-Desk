<script lang="ts">
	// Computer-use glow on the Screen frame (TD-3402). CSS overlay on the
	// preview, not the pane and not a window-chrome change. Design mode
	// owns that pointer path, so the glow yields while it is on.
	import { cuIndicators } from '../screen-indicator.svelte.js';
	import { reducedMotionIndicators } from '../screen-indicator';
	import { settings } from '../settings.svelte.js';
	import { design } from '../design.svelte.js';

	let show = $derived(cuIndicators.live && settings.cuGlow && !design.enabled);
	let staticGlow = $derived(reducedMotionIndicators(cuIndicators.prefersReducedMotion).staticGlow);
</script>

{#if show}
	<div
		class="glow"
		data-part="glow"
		class:glow--static={staticGlow}
		data-state={staticGlow ? 'static' : undefined}
		aria-hidden="true"
	></div>
{/if}

<style>
	.glow {
		position: absolute;
		inset: 0;
		pointer-events: none;
		border: calc(var(--border-width) * 2) solid var(--color-live);
		box-shadow: 0 0 var(--space-3) color-mix(in srgb, var(--color-live) 22%, transparent);
		animation: glow-pulse 3.2s step-end infinite;
	}

	.glow--static {
		animation: none;
		box-shadow: none;
	}

	/* Held steps, not a curve: see dot-pulse in app.css. */
	@keyframes glow-pulse {
		0%, 100% { opacity: 0.65; }
		6.25%, 93.75% { opacity: 0.661; }
		12.5%, 87.5% { opacity: 0.695; }
		18.75%, 81.25% { opacity: 0.752; }
		25%, 75% { opacity: 0.825; }
		31.25%, 68.75% { opacity: 0.898; }
		37.5%, 62.5% { opacity: 0.955; }
		43.75%, 56.25% { opacity: 0.989; }
		50% { opacity: 1; }
	}

	@media (prefers-reduced-motion: reduce) {
		.glow {
			animation: none;
			box-shadow: none;
		}
	}
</style>
