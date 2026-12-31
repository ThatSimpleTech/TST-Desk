<script lang="ts">
	// A card that waits behind the open one, as one line (TD-5567): what it is,
	// what it is about, and nothing to answer it with. The whole line is the
	// button that opens it. See proposal-fold.svelte.ts.
	import CardSign from './CardSign.svelte';
	import Icon from './Icon.svelte';
	import type { IconName } from '../icons';
	import { look } from '../looks/store.svelte.js';

	interface Props {
		title: string;
		/** What tells it from another of its kind: the file, the job. */
		about: string;
		icon: IconName;
		/** In Retro too the line keeps the card's sign, small: a request for a yes. */
		signed?: boolean;
		/** What the sign says only to the eye. */
		spoken?: string;
		onopen: () => void;
	}

	let { title, about, icon, signed = false, spoken, onopen }: Props = $props();
</script>

<button class="line" data-part="proposal-line row-button" type="button" aria-expanded="false" onclick={onopen}>
	<!-- Retro's sign is as high as three lines; a rolled up box has only its bar. -->
	{#if look.current === 'modern'}<CardSign name="ask" {icon} />{/if}
	<span class="title" data-part="proposal-line-title title"
		>{#if signed && look.current === 'retro'}<span class="sign" data-part="proposal-line-sign" aria-hidden="true"><Icon name={icon} /></span>{/if}{title}{#if spoken}<span class="spoken" data-part="proposal-line-spoken">{` · ${spoken}`}</span>{/if}</span
	>
	<span class="about" data-part="proposal-line-about hint">{about}</span>
	<span class="caret" data-part="proposal-line-caret" aria-hidden="true"><Icon name="chevron-down" size={14} /></span>
</button>

<style>
	.line {
		display: flex;
		align-items: center;
		gap: var(--space-3);
		width: 100%;
		min-width: 0;
		padding: 0;
		border: 0;
		background: transparent;
		color: var(--color-ink);
		font: inherit;
		text-align: left;
		cursor: pointer;
	}

	/* A long name has a second row before the arrow is pushed out. */
	.title {
		flex: 0 1 auto;
		min-width: 0;
		font-size: var(--text-base);
		font-weight: var(--weight-medium);
	}

	.spoken {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
		white-space: nowrap;
	}

	.sign {
		margin-right: var(--space-2);
	}

	.about {
		flex: 1;
		min-width: 0;
		overflow: hidden;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.caret {
		display: inline-flex;
		flex: none;
	}
</style>
