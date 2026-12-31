<script lang="ts">
	// Settings → Appearance → Look (TD-5567): Modern, Classic or Retro, saved
	// for this device like the theme. One radio group of picture tiles, worked
	// like the background's: arrow keys move the choice, Tab leaves the group.
	// Three wide tiles with a drawn window in each, so they don't read as a
	// second row of backgrounds.
	import { LOOKS, lookInfo } from '../looks/looks';
	import { look, setLook } from '../looks/store.svelte.js';
	import { moveTo } from '../radio-keys';
	import LookPicture from './LookPicture.svelte';

	let tiles: HTMLButtonElement[] = $state([]);

	function onKey(event: KeyboardEvent, index: number): void {
		const next = moveTo(event, index, LOOKS.length);
		if (next === null) return;
		setLook(LOOKS[next].id);
		tiles[next]?.focus();
	}
</script>

<p class="title" data-part="settings-title title group-title" id="look-title">Look</p>
<div class="tiles" data-part="settings-tiles choices" role="radiogroup" aria-labelledby="look-title" aria-describedby="look-hint">
	{#each LOOKS as option, index (option.id)}
		{@const chosen = look.current === option.id}
		<button
			bind:this={tiles[index]}
			class="tile"
			data-part="settings-tile tile"
			class:tile--active={chosen}
			data-state={chosen ? 'active' : undefined}
			type="button"
			role="radio"
			aria-checked={chosen}
			aria-label={option.label}
			tabindex={chosen ? 0 : -1}
			onclick={() => setLook(option.id)}
			onkeydown={(event) => onKey(event, index)}
		>
			<span class="picture" data-part="settings-picture"><LookPicture look={option.id} /></span>
			<span class="name" data-part="settings-name">{option.label}</span>
		</button>
	{/each}
</div>
<p class="hint" data-part="settings-hint hint" id="look-hint">{lookInfo(look.current).blurb}</p>

<style>
	.title {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
		margin: 0;
	}

	.tiles {
		display: grid;
		grid-template-columns: repeat(3, minmax(0, 1fr));
		gap: var(--space-2);
		margin-top: var(--space-3);
	}

	.tile {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		min-width: 0;
		padding: var(--space-1);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		color: var(--color-ink-secondary);
		text-align: left;
		cursor: pointer;
		transition:
			border-color var(--transition-fast),
			box-shadow var(--transition-fast),
			color var(--transition-fast);
	}

	.tile:hover {
		border-color: var(--color-ink-muted);
		color: var(--color-ink);
	}

	.tile--active,
	.tile--active:hover {
		border-color: var(--color-selected);
		box-shadow: 0 0 0 var(--border-width) var(--color-selected);
		color: var(--color-ink);
	}

	.picture {
		display: block;
		aspect-ratio: 16 / 10;
		overflow: hidden;
		border-radius: var(--radius-sm);
	}

	.name {
		padding: 0 var(--space-1) var(--space-1);
		font-size: var(--text-sm);
	}

	.hint {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: var(--space-3) 0 0;
	}
</style>
