<script lang="ts">
	// A restart, an update or a crash cut this turn, and it goes on by itself
	// (TD-5587). The line stays in the reply; Stop goes with the turn.
	import { cancelTurn, chat } from '../../chat-store.svelte.js';
	import { ws } from '../../connection-status.svelte.js';
	import { sessionMachineUp } from '../../machines.svelte.js';

	let { live }: { live: boolean } = $props();

	const away = $derived(ws.state !== 'connected' || !sessionMachineUp(chat.sessionId));
</script>

<p class="resumed" data-part="message-resumed" role="note">
	<span>TST Desk restarted. The agent goes on.</span>
	{#if live}
		<button class="stop" data-part="message-resumed-stop button" type="button" disabled={away} onclick={cancelTurn}
			>Stop</button
		>
	{/if}
</p>

<style>
	.resumed {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: var(--space-2);
		margin: var(--space-1) 0;
		font-size: var(--text-sm);
		color: var(--color-ink);
	}

	.stop {
		padding: var(--space-1) var(--space-3);
		font: inherit;
		color: var(--color-ink);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		cursor: pointer;
	}

	.stop:disabled {
		opacity: 0.5;
		cursor: default;
	}

	.stop:focus-visible {
		outline: 2px solid var(--color-accent);
		outline-offset: 2px;
	}
</style>
