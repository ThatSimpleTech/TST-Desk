<script lang="ts">
	// A frame around things that belong together, with its heading in the line,
	// as property sheets have them (TD-5567). Only in Retro: the other looks get
	// the children alone, where they always were. A heading that is already
	// among them is marked `group-title`, and what only holds a run of rows is
	// marked `group-rows`; `title` gives a heading to a group that has none.
	import type { Snippet } from 'svelte';
	import { look } from '../looks/store.svelte.js';

	let { title, children }: { title?: string; children: Snippet } = $props();

	const uid = $props.id();
</script>

{#if look.current === 'retro'}
	<div
		data-part="group-frame"
		role={title === undefined ? undefined : 'group'}
		aria-labelledby={title === undefined ? undefined : `${uid}-title`}
	>
		{#if title !== undefined}<p data-part="group-title title" id="{uid}-title">{title}</p>{/if}
		{@render children()}
	</div>
{:else}
	{@render children()}
{/if}
