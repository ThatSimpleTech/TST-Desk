<script lang="ts">
	// The window in one look, drawn small for its tile in Settings →
	// Appearance (TD-5567). It shows what that look does, not what the window
	// wears now, so its colours are the --pic-* tokens and not the look's own;
	// they follow the theme.
	import type { LookId } from '../looks/looks';

	let { look }: { look: LookId } = $props();
</script>

<svg class="pic pic--{look}" viewBox="0 0 160 100" aria-hidden="true">
	<rect class="ground" width="160" height="100" />
	{#if look === 'modern'}
		<path class="strong" d="M7 6.5h13" />
		<rect class="soft" x="4" y="13" width="32" height="7" rx="2.5" />
		<path class="text" d="M9 27h12M9 34h15" />
		<rect class="card" x="3.5" y="42.5" width="33" height="9" rx="2.5" />
		<path class="strong" d="M8.5 47h17" />
		<path class="text" d="M9 59h14M9 67h18M9 75h11" />
		<circle class="mark" cx="33" cy="59" r="1.8" />
		<path class="strong" d="M45 6.5h22" />
		<path class="text" d="M138.5 6.5h1M145.5 6.5h1M152.5 6.5h1" />
		<rect class="card" x="40.5" y="12.5" width="77" height="77" rx="4.5" />
		<rect class="card" x="121.5" y="12.5" width="35" height="77" rx="4.5" />
		<rect class="field-soft" x="77" y="18" width="35" height="10" rx="3.5" />
		<path class="text" d="M82 23h24M47 38h46M47 45h58M47 52h32M127 20h9M127 30h21M127 37h16M127 44h23" />
		<rect class="field-soft" x="46" y="72" width="66" height="12" rx="4" />
		<path class="text" d="M51 78h20" />
		<circle class="button" cx="106" cy="78" r="3.6" />
		<path class="text" d="M46 95h11M129 95h7M143 95h9" />
	{:else if look === 'classic'}
		<rect class="card" x="-1" y="-1" width="162" height="17" />
		<path class="strong" d="M7 8h20" />
		<path class="text" d="M36 8h16" />
		<rect class="mark" x="133" y="5" width="20" height="6" rx="3" />
		<rect class="panel" y="16" width="44" height="84" />
		<path class="edge" d="M44.5 16v84" />
		<rect class="lifted" x="4" y="28" width="36" height="12" rx="3" />
		<path class="mark-line" d="M5 30v8" />
		<path class="text" d="M10 34h22M10 48h18M10 60h24M10 72h15" />
		<circle class="halo" cx="102" cy="52" r="26" />
		<circle class="halo" cx="102" cy="52" r="38" />
		<rect class="soft" x="98" y="22" width="52" height="14" rx="6" />
		<path class="text" d="M104 29h36M54 48h70M54 56h84" />
		<path class="edge" d="M54 64.5h96" />
		<rect class="card" x="53.5" y="74.5" width="98" height="19" rx="8" />
		<path class="text" d="M61 84h28" />
		<rect class="mark" x="136" y="79" width="10" height="10" rx="4" />
	{:else}
		<g shape-rendering="crispEdges">
			<rect class="title" x="2" y="2" width="156" height="11" />
			<path class="title-text" d="M7 7.5h30" />
			<path class="title-box" d="M137 5h5v5h-5zM146 5h5v5h-5z" />
			<rect class="field" x="4" y="17" width="42" height="70" />
			<path class="shade" d="M4 87V17h42" />
			<path class="light" d="M46 17v70H4" />
			<rect class="title" x="6" y="28" width="38" height="9" />
			<path class="title-text" d="M10 32.5h22" />
			<path class="text" d="M10 23h18M10 43h24M10 53h15M10 63h20" />
			<rect class="field" x="50" y="17" width="106" height="51" />
			<path class="shade" d="M50 68V17h106" />
			<path class="light" d="M156 17v51H50" />
			<path class="shade" d="M102 22h48v11h-48z" />
			<path class="text" d="M107 27.5h34M56 42h70M56 50h84M56 58h46" />
			<rect class="field" x="50" y="72" width="82" height="15" />
			<path class="shade" d="M50 87V72h82" />
			<path class="light" d="M132 72v15H50" />
			<path class="strong" d="M55 79.5h24" />
			<path class="light" d="M136 87V72h20" />
			<path class="shade" d="M156 72v15h-20" />
			<path class="strong" d="M141 79.5h10" />
			<path class="shade" d="M4 97v-6h152" />
			<path class="text" d="M8 94.5h26M120 94.5h30" />
		</g>
	{/if}
</svg>

<style>
	.pic {
		display: block;
		width: 100%;
		height: 100%;
		fill: none;
		stroke: none;
	}

	.pic--modern {
		--pic-ground: var(--pic-modern-ground);
		--pic-card: var(--pic-modern-card);
		--pic-soft: var(--pic-modern-soft);
		--pic-edge: var(--pic-modern-edge);
		--pic-text: var(--pic-modern-text);
		--pic-strong: var(--pic-modern-strong);
		--pic-mark: var(--pic-modern-mark);
	}

	.pic--classic {
		--pic-ground: var(--pic-classic-ground);
		--pic-panel: var(--pic-classic-panel);
		--pic-card: var(--pic-classic-card);
		--pic-soft: var(--pic-classic-soft);
		--pic-edge: var(--pic-classic-edge);
		--pic-text: var(--pic-classic-text);
		--pic-strong: var(--pic-classic-strong);
		--pic-mark: var(--pic-classic-mark);
	}

	.pic--retro {
		--pic-ground: var(--pic-retro-ground);
		--pic-card: var(--pic-retro-field);
		--pic-text: var(--pic-retro-text);
		--pic-strong: var(--pic-retro-strong);
	}

	.ground {
		fill: var(--pic-ground);
	}

	.panel {
		fill: var(--pic-panel);
	}

	.soft {
		fill: var(--pic-soft);
	}

	/* Modern's message box, lighter than the search field on the desk. */
	.field-soft {
		fill: var(--pic-modern-field);
	}

	.lifted {
		fill: var(--pic-card);
	}

	.card {
		fill: var(--pic-card);
		stroke: var(--pic-edge);
	}

	.edge {
		stroke: var(--pic-edge);
	}

	.halo {
		stroke: var(--pic-mark);
		stroke-width: 1.5;
		stroke-dasharray: 1.5 4;
		opacity: 0.35;
	}

	.mark {
		fill: var(--pic-mark);
	}

	.mark-line {
		stroke: var(--pic-mark);
		stroke-width: 2;
	}

	.button {
		fill: var(--pic-strong);
	}

	.text {
		stroke: var(--pic-text);
		stroke-width: 2.5;
	}

	.strong {
		stroke: var(--pic-strong);
		stroke-width: 3;
	}

	.pic--modern .text,
	.pic--modern .strong,
	.pic--classic .text,
	.pic--classic .strong {
		stroke-linecap: round;
	}

	.pic--modern .text {
		stroke-width: 2;
	}

	.pic--modern .strong {
		stroke-width: 2.5;
	}

	.title {
		fill: var(--pic-retro-title);
	}

	.title-text {
		stroke: var(--pic-retro-title-text);
		stroke-width: 3;
	}

	.title-box {
		fill: var(--pic-retro-ground);
	}

	.field {
		fill: var(--pic-retro-field);
	}

	.light {
		stroke: var(--pic-retro-light);
	}

	.shade {
		stroke: var(--pic-retro-shade);
	}
</style>
