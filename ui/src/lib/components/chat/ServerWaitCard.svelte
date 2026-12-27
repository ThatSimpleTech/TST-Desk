<script lang="ts">
	// The turn waits for its model server and goes on by itself. This stands
	// where the failure card would, under the row the turn has got to. The
	// status under the chat says it once to a screen reader; the clock in here
	// is no live region, or every new try would be read out.
	import type { ProviderWait } from "../../protocol";
	import { cancelTurn, chat, tryServerNow } from "../../chat-store.svelte.js";
	import { focusComposer } from "../../composer-focus";
	import { ws } from "../../connection-status.svelte.js";
	import { sessionMachineUp } from "../../machines.svelte.js";
	import { SERVER_WAIT, waitLines } from "../../server-wait";
	import CardSign from '../CardSign.svelte';

	let { waiting }: { waiting: ProviderWait } = $props();

	let now = $state(Date.now());
	$effect(() => {
		const tick = setInterval(() => (now = Date.now()), 1000);
		return () => clearInterval(tick);
	});

	/** The wait Try now was pressed in, by its next try: a later one is new. */
	let pressed: string | null = $state(null);
	const trying = $derived(pressed === waiting.next_try || now >= Date.parse(waiting.next_try));
	const lines = $derived(waitLines(waiting, now, trying));
	const away = $derived(ws.state !== "connected" || !sessionMachineUp(chat.sessionId));

	function tryNow(): void {
		if (!trying && tryServerNow()) pressed = waiting.next_try;
	}

	// The card goes by itself, and a press from the keyboard leaves the cursor
	// in it: the message box is where it goes on.
	let card: HTMLElement | null = $state(null);
	$effect(() => {
		const own = card;
		return () => {
			if (own?.contains(document.activeElement)) focusComposer();
		};
	});
</script>

<section class="wait-card" data-part="wait-card card card-box" aria-label={SERVER_WAIT} bind:this={card}>
	<CardSign name="wait" />
	<p class="title" data-part="wait-title card-title title">{SERVER_WAIT}</p>
	<p class="body" data-part="wait-body">{lines.body}</p>
	<p class="past" data-part="wait-past">{lines.past}</p>
	<div class="actions" data-part="wait-actions card-actions actions">
		<!-- Not `disabled` while the server is asked: that would drop the focus
		     of whoever just pressed it. -->
		<button
			class="action action--first"
			data-part="wait-action button button-primary"
			type="button"
			disabled={away}
			aria-disabled={trying ? "true" : undefined}
			onclick={tryNow}>Try now</button
		>
		<button class="action" data-part="wait-action button" type="button" disabled={away} onclick={cancelTurn}>Stop</button>
	</div>
</section>

<style>
	/* The failure card's look (FailureCard.svelte). */
	.wait-card {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		margin-top: var(--space-3);
		padding: var(--space-3) var(--space-4);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
	}

	p {
		margin: 0;
	}

	.title {
		font-weight: var(--weight-semibold);
	}

	.body,
	.past {
		color: var(--color-ink-secondary);
	}

	.body {
		overflow-wrap: anywhere;
	}

	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
	}

	.action {
		padding: var(--space-2) var(--space-3);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		cursor: pointer;
	}

	.action--first {
		color: var(--color-on-primary);
		background: var(--color-primary);
		border-color: var(--color-primary);
	}

	.action:disabled,
	.action[aria-disabled="true"] {
		opacity: 0.5;
		cursor: not-allowed;
	}
</style>
