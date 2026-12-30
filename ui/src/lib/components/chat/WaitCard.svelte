<script lang="ts">
	// The turn waits and goes on by itself: for its model server, for a command
	// or for a time. This stands under the row the turn has got to. The status
	// under the chat says it once to a screen reader; nothing in here is a live
	// region, or a clock in it would be read out again and again.
	import { cancelTurn, chat } from "../../chat-store.svelte.js";
	import { focusComposer } from "../../composer-focus";
	import { ws } from "../../connection-status.svelte.js";
	import { sessionMachineUp } from "../../machines.svelte.js";
	import CardSign from "../CardSign.svelte";

	interface Props {
		title: string;
		body: string;
		past?: string;
		/** The button before Stop, and whether it was pressed already. */
		action: string;
		pressed: boolean;
		onpress: () => void;
	}
	let { title, body, past = "", action, pressed, onpress }: Props = $props();

	const away = $derived(ws.state !== "connected" || !sessionMachineUp(chat.sessionId));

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

<section class="wait-card" data-part="wait-card card card-box" aria-label={title} bind:this={card}>
	<CardSign name="wait" />
	<p class="title" data-part="wait-title card-title title">{title}</p>
	{#if body !== ""}<p class="body" data-part="wait-body">{body}</p>{/if}
	{#if past !== ""}<p class="past" data-part="wait-past">{past}</p>{/if}
	<div class="actions" data-part="wait-actions card-actions actions">
		<!-- Not `disabled` once it was pressed: that would drop the focus of
		     whoever just pressed it. -->
		<button
			class="action action--first"
			data-part="wait-action button button-primary"
			type="button"
			disabled={away}
			aria-disabled={pressed ? "true" : undefined}
			onclick={() => {
				if (!pressed) onpress();
			}}>{action}</button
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
