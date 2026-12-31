<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import '../app.css';
	import favicon from '#lib/assets/favicon.svg';
	import BackgroundHost from '#lib/components/backgrounds/BackgroundHost.svelte';
	import { shows } from '#lib/backgrounds/prefs.js';
	import { background, startBackground } from '#lib/backgrounds/store.svelte.js';
	import { startLook } from '#lib/looks/store.svelte.js';
	import { startPhoneBars } from '#lib/looks/phone-bars.js';
	import { connect, disconnect } from '#lib/connection-status.svelte.js';
	import { startMachines } from '#lib/machines.svelte.js';
	import { beginSafeStart } from '#lib/safe-start.svelte.js';
	import { signalPainted } from '#lib/paint-signal.js';

	let { children } = $props();

	const isQuickEntry = $derived(page.url.pathname === '/quick-entry');

	onMount(() => {
		// The paired-computer list (TD-5015) follows the connection for the
		// window's whole life: the rail, the composer and Settings all read it.
		const offMachines = isQuickEntry ? () => {} : startMachines();
		// A look (TD-5567) picked in another window of the app shows here too.
		const offLook = startLook();
		// In the Android app the phone's bars take the look's colours.
		const offPhoneBars = startPhoneBars();
		// The picked background (TD-5202) follows the OS reduced-motion
		// setting and choices made in the app's other windows.
		const offBackground = startBackground();
		// CHAT-01: a safe start, if one was asked for, before the first list.
		if (!isQuickEntry) beginSafeStart();
		connect();
		// TD-5427: without this the host treats the window as blank.
		signalPainted();
		return () => {
			offMachines();
			offBackground();
			offPhoneBars();
			offLook();
			disconnect();
		};
	});
</script>

<svelte:head>
	<link rel="icon" href={favicon} />
</svelte:head>

{#if isQuickEntry}
	{@render children()}
{:else}
	<!-- The quick-entry card paints its own ground over the whole window,
	     so it gets no background layer to hide. -->
	<BackgroundHost layer="window" />
	<!-- A look with sheets of its own (TD-5567) has to clear one for the
	     background, so the frame says when there is one to see. -->
	<main class="app-frame" data-state={background.id !== 'off' && shows(background) ? 'backdrop' : undefined}>
		{@render children()}
	</main>
{/if}

<style>
	.app-frame {
		display: flex;
		flex-direction: column;
		height: 100vh;
		overflow: hidden;
	}

	/* Cards that wait can need more than the window has: what does not fit is
	   scrolled to, and never out of reach. */
	.app-frame:has(> :global([data-part~='bar'])) {
		overflow-y: auto;
	}
</style>
