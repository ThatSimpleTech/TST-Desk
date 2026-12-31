<script lang="ts">
	// The speaker under a finished reply (TD-5509): tap to hear it, tap again
	// to stop. Styled by the row it sits in (MessageBubble's `.action`).
	import Icon from "../Icon.svelte";
	import { readAloud, toggleReadAloud } from "../../read-aloud.svelte.js";

	let { messageId, text }: { messageId: string; text: string } = $props();

	const active = $derived(readAloud.messageId === messageId);
	const label = $derived(
		!active ? "Read aloud" : readAloud.speaking ? "Stop reading" : "Getting the voice ready. Click to stop",
	);
</script>

<button
	class="speaker"
	data-part="read-aloud-button icon-button"
	class:waiting={active && !readAloud.speaking}
	data-state={(active && !readAloud.speaking) ? 'waiting' : undefined}
	type="button"
	title={label}
	aria-label={label}
	aria-pressed={active}
	onclick={() => toggleReadAloud(messageId, text)}
>
	<Icon name={active ? "stop" : "speaker"} size={14} filled={active} />
</button>

<style>
	.speaker {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		padding: var(--space-1);
		color: var(--color-ink-muted);
		background: transparent;
		border: none;
		border-radius: var(--radius-sm);
		cursor: pointer;
	}

	.speaker[aria-pressed="true"] {
		color: var(--color-active-ink);
	}

	.speaker:hover {
		color: var(--color-ink);
		background: var(--color-sunken);
	}

	.speaker:focus-visible {
		outline: var(--focus-ring);
		outline-offset: 1px;
	}

	.waiting {
		animation: waiting 1.2s step-end infinite;
	}

	/* Held steps, not a curve: see dot-pulse in app.css. */
	@keyframes waiting {
		0%, 100% { opacity: 1; }
		6.25%, 93.75% { opacity: 0.98; }
		12.5%, 87.5% { opacity: 0.916; }
		18.75%, 81.25% { opacity: 0.81; }
		25%, 75% { opacity: 0.675; }
		31.25%, 68.75% { opacity: 0.54; }
		37.5%, 62.5% { opacity: 0.434; }
		43.75%, 56.25% { opacity: 0.37; }
		50% { opacity: 0.35; }
	}

	@media (prefers-reduced-motion: reduce) {
		.waiting {
			animation: none;
			opacity: 0.6;
		}
	}
</style>
