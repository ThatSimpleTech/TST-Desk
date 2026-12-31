<script lang="ts">
	// Settings → Appearance → Background (TD-5202): pick the background, or
	// turn it off, how strongly the veil behind the panes quiets it, and the
	// Also behind chats, Motion and Click ripples switches. Saved per device,
	// like the theme, and for the look the window wears (TD-5567).
	//
	// Each tile shows the real background in miniature — the same component
	// the window uses, drawn into the tile — held still until the pointer or
	// the keyboard focus is on it, then it comes alive. Picking one swaps the
	// window behind this dialog straight away. The tiles are one radio
	// group: arrow keys move the choice, Tab leaves the group.
	//
	// Only keyboard focus counts: Chromium and WebKitGTK also focus a button
	// that is clicked, and a clicked tile would otherwise keep a second copy
	// of the window's background running until focus moved on. That rule is
	// the whole rule for a tile: the window's own background also holds
	// still while another window has the focus, and a tile does not
	// (markPreviews).
	//
	// Strength is a second radio group of two, Subtle and Vivid, in the
	// theme's pill style. It only thins a veil, so it stands down for Off and
	// Halo, which have none, and says so.
	import { BACKGROUNDS, backgroundInfo, type BackgroundId } from '../backgrounds/catalog';
	import { STRENGTHS, type BackgroundStrength } from '../backgrounds/prefs';
	import { moveTo } from '../radio-keys';
	import { markPreviews } from '../backgrounds/preview';
	import {
		background,
		setBackground,
		setBackgroundBehindChats,
		setBackgroundMotion,
		setBackgroundRipples,
		setBackgroundStrength,
	} from '../backgrounds/store.svelte.js';
	import BackgroundOrbit from '../BackgroundOrbit.svelte';
	import { WINDOW_LAYERS, WINDOW_VEILS } from './backgrounds/registry';

	markPreviews();

	let hovered: BackgroundId | null = $state(null);
	let focused: BackgroundId | null = $state(null);
	let tiles: HTMLButtonElement[] = $state([]);
	let strengths: HTMLButtonElement[] = $state([]);

	const canMove = $derived(background.motion && !background.reducedMotion);
	const isOff = $derived(background.id === 'off');
	const veiled = $derived(WINDOW_VEILS[background.id] !== null);

	const STRENGTH_LABEL: Record<BackgroundStrength, string> = { subtle: 'Subtle', vivid: 'Vivid' };

	function live(id: BackgroundId): boolean {
		return canMove && (hovered === id || focused === id);
	}

	/** Focus the browser would ring: from the keyboard, not a click. An
	 *  engine without :focus-visible counts any focus, as before. */
	function keyboardFocus(el: Element): boolean {
		try {
			return el.matches(':focus-visible');
		} catch {
			return true;
		}
	}

	function onKey(event: KeyboardEvent, index: number): void {
		const next = moveTo(event, index, BACKGROUNDS.length);
		if (next === null) return;
		setBackground(BACKGROUNDS[next].id);
		tiles[next]?.focus();
	}

	function onStrengthKey(event: KeyboardEvent, index: number): void {
		const next = moveTo(event, index, STRENGTHS.length);
		if (next === null) return;
		setBackgroundStrength(STRENGTHS[next]);
		strengths[next]?.focus();
	}
</script>

<div class="group" data-part="settings-group group-rows">
	<p class="title" data-part="settings-title title group-title" id="background-title">Background</p>
	<div class="tiles" data-part="settings-tiles choices" role="radiogroup" aria-labelledby="background-title">
		{#each BACKGROUNDS as option, index (option.id)}
			{@const Layer = WINDOW_LAYERS[option.id]}
			{@const chosen = background.id === option.id}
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
				onclick={() => setBackground(option.id)}
				onkeydown={(event) => onKey(event, index)}
				onpointerenter={() => (hovered = option.id)}
				onpointerleave={() => (hovered = null)}
				onfocus={(event) => (focused = keyboardFocus(event.currentTarget) ? option.id : null)}
				onblur={() => (focused = null)}
			>
				<span class="preview" data-part="settings-preview">
					{#if option.id === 'classic'}
						<span class="preview-band" data-part="settings-preview-band" aria-hidden="true"></span>
						<BackgroundOrbit animate={live(option.id)} fill="parent" />
					{:else if Layer}
						<Layer animate={live(option.id)} fill="parent" />
					{:else}
						<span class="off-mark" data-part="settings-off-mark" aria-hidden="true"></span>
					{/if}
				</span>
				<span class="name" data-part="settings-name">{option.label}</span>
			</button>
		{/each}
	</div>
	{#if !isOff}
		<p class="hint" data-part="settings-hint hint">{backgroundInfo(background.id).blurb}</p>
	{/if}

	<div class="row" data-part="settings-row">
		<p class="title" data-part="settings-title title" id="background-strength-title">Strength</p>
		<div class="seg" data-part="settings-seg choices" role="radiogroup" aria-labelledby="background-strength-title">
			{#each STRENGTHS as option, index (option)}
				{@const chosen = background.strength === option}
				<button
					bind:this={strengths[index]}
					class="choice"
					data-part="settings-choice choice"
					class:choice--active={chosen && veiled}
					data-state={(chosen && veiled) ? 'active' : undefined}
					type="button"
					role="radio"
					aria-checked={chosen}
					tabindex={chosen ? 0 : -1}
					disabled={!veiled}
					onclick={() => setBackgroundStrength(option)}
					onkeydown={(event) => onStrengthKey(event, index)}>{STRENGTH_LABEL[option]}</button
				>
			{/each}
		</div>
	</div>
	{#if !isOff && veiled && background.strength === 'vivid'}
		<p class="hint" data-part="settings-hint hint">Vivid increases background contrast; subtle text may be harder to read.</p>
	{/if}

	<div class="row" data-part="settings-row settings-tick">
		<p class="title" data-part="settings-title title" id="background-chats-title">Also behind chats</p>
		<button
			class="choice"
			data-part="settings-switch switch"
			class:choice--active={background.behindChats && !isOff}
			data-state={background.behindChats && !isOff ? 'on' : 'off'}
			type="button"
			role="switch"
			aria-labelledby="background-chats-title"
			aria-checked={background.behindChats}
			disabled={isOff}
			onclick={() => setBackgroundBehindChats(!background.behindChats)}
			>{background.behindChats ? 'On' : 'Off'}</button
		>
	</div>
	{#if !isOff && !background.behindChats}
		<p class="hint" data-part="settings-hint hint">Shown on the start screen and other screens without a chat.</p>
	{/if}

	<div class="row" data-part="settings-row settings-tick">
		<p class="title" data-part="settings-title title" id="background-motion-title">Motion</p>
		<button
			class="choice"
			data-part="settings-switch switch"
			class:choice--active={background.motion && !isOff}
			data-state={background.motion && !isOff ? 'on' : 'off'}
			type="button"
			role="switch"
			aria-labelledby="background-motion-title"
			aria-checked={background.motion}
			disabled={isOff}
			onclick={() => setBackgroundMotion(!background.motion)}>{background.motion ? 'On' : 'Off'}</button
		>
	</div>
	<div class="row" data-part="settings-row settings-tick">
		<p class="title" data-part="settings-title title" id="background-ripples-title">Click ripples</p>
		<button
			class="choice"
			data-part="settings-switch switch"
			class:choice--active={background.ripples && !isOff}
			data-state={background.ripples && !isOff ? 'on' : 'off'}
			type="button"
			role="switch"
			aria-labelledby="background-ripples-title"
			aria-checked={background.ripples}
			disabled={isOff}
			onclick={() => setBackgroundRipples(!background.ripples)}>{background.ripples ? 'On' : 'Off'}</button
		>
	</div>
	{#if background.reducedMotion}
		<p class="hint" data-part="settings-hint hint" id="background-motion-help">System reduced-motion is enabled.</p>
	{/if}
</div>

<style>
	.group {
		margin-top: var(--space-4);
		padding-top: var(--space-4);
		border-top: var(--border-width) solid var(--color-hairline);
	}

	.title {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
		margin: 0;
	}

	.tiles {
		display: grid;
		grid-template-columns: repeat(auto-fill, minmax(7rem, 1fr));
		gap: var(--space-2);
		margin-top: var(--space-3);
	}

	.tile {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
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

	/* A box of the page ground with the background drawn inside it; the
	   stacking context keeps the layers in the tile. */
	.preview {
		position: relative;
		display: block;
		aspect-ratio: 16 / 10;
		overflow: hidden;
		isolation: isolate;
		border-radius: var(--radius-sm);
		background: var(--color-ground);
	}

	/* Halo's light under the header, in miniature. */
	.preview-band {
		position: absolute;
		inset: 0;
		background: radial-gradient(
			ellipse 70% 45% at 30% 0%,
			color-mix(in srgb, var(--color-accent) 30%, transparent),
			transparent 100%
		);
	}

	/* Off: the plain ground, marked with a quiet slashed circle. */
	.off-mark {
		position: absolute;
		top: 50%;
		left: 50%;
		width: var(--space-6);
		height: var(--space-6);
		transform: translate(-50%, -50%) rotate(-45deg);
		border: calc(var(--border-width) * 1.5) solid var(--color-ink-muted);
		border-radius: var(--radius-full);
		opacity: 0.55;
	}

	.off-mark::after {
		content: '';
		position: absolute;
		top: 50%;
		left: 0;
		right: 0;
		border-top: calc(var(--border-width) * 1.5) solid var(--color-ink-muted);
	}

	.name {
		padding: 0 var(--space-1) var(--space-1);
		font-size: var(--text-xs);
	}

	.hint {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: var(--space-3) 0 0;
	}

	.row {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
		margin-top: var(--space-3);
	}

	.seg {
		display: inline-flex;
		gap: var(--space-1);
	}

	.choice {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.choice--active {
		color: var(--color-on-selected);
		background: var(--color-selected);
		border-color: var(--color-selected);
	}

	.choice:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}
</style>
