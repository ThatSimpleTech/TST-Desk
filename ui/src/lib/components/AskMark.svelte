<script lang="ts">
	// The mark before the title of a card that asks (TD-5567). In Modern every
	// such card is a plain sheet, so the yellow mark is what says that it
	// waits. The other looks say it with the card's own edge and draw nothing.
	import Icon from './Icon.svelte';
	import type { IconName } from '../icons';
	import { look } from '../looks/store.svelte.js';

	let { icon }: { icon: IconName } = $props();
</script>

{#if look.current === 'modern'}<span data-part="ask-mark" aria-hidden="true"><Icon name={icon} size={16} /></span>{/if}
