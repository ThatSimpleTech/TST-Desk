<script lang="ts">
	// Under a reply whose speaker was tapped, when it cannot be read yet
	// (TD-5509): the one-time download, how far it is, or what went wrong.
	import { formatBytes } from "../../attachments";
	import { dismissReadAloud, downloadVoice, readAloud } from "../../read-aloud.svelte.js";

	let { messageId }: { messageId: string } = $props();

	const problem = $derived(readAloud.problem?.messageId === messageId ? readAloud.problem.text : null);
	const voice = $derived(readAloud.offeredFor === messageId ? readAloud.voice : null);
	const size = $derived(formatBytes(voice?.total_bytes ?? 0));
	const percent = $derived(
		voice?.total_bytes ? Math.floor(((voice.received_bytes ?? 0) * 100) / voice.total_bytes) : 0,
	);
</script>

{#if problem !== null}
	<div class="note" data-part="read-aloud-note notice" role="alert">
		<p>{problem}</p>
		<button data-part="button" type="button" onclick={dismissReadAloud}>OK</button>
	</div>
{:else if voice?.status === "absent"}
	<div class="note" data-part="read-aloud-note notice" role="group" aria-label="Read aloud">
		{#if voice.detail}<p class="warn" data-part="read-aloud-warn notice" role="alert">{voice.detail}</p>{/if}
		<p>
			To read replies aloud, your computer downloads an English voice once ({size}). After that it
			works offline, and your messages are never sent anywhere to be read.
		</p>
		<button class="primary" data-part="read-aloud-primary button button-primary" type="button" onclick={downloadVoice}>
			{voice.detail ? "Try again" : `Download ${size}`}
		</button>
		<button data-part="button" type="button" onclick={dismissReadAloud}>Not now</button>
	</div>
{:else if voice?.status === "downloading"}
	<div class="note" data-part="read-aloud-note notice" role="group" aria-label="Read aloud">
		<p>Downloading the voice: {percent}% of {size}. This reply is read when it is done.</p>
		<progress max="100" value={percent} aria-label="Voice download"></progress>
	</div>
{:else if voice?.status === "unavailable"}
	<div class="note" data-part="read-aloud-note notice" role="alert">
		<p>Replies cannot be read aloud here. {voice.detail}</p>
		<button data-part="button" type="button" onclick={dismissReadAloud}>OK</button>
	</div>
{/if}

<style>
	.note {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: var(--space-2);
		max-width: 34rem;
		margin-top: var(--space-1);
		padding: var(--space-3);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: var(--color-sunken);
		border-radius: var(--radius-md);
	}

	p {
		flex-basis: 100%;
		margin: 0;
	}

	.warn {
		color: var(--color-warn);
	}

	progress {
		width: 100%;
		accent-color: var(--color-accent);
	}

	button {
		padding: var(--space-1) var(--space-3);
		font: inherit;
		color: var(--color-ink-secondary);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-pill);
		cursor: pointer;
	}

	button:hover {
		color: var(--color-ink);
		background: var(--color-lifted);
	}

	button:focus-visible {
		outline: var(--focus-ring);
		outline-offset: 1px;
	}

	.primary {
		color: var(--color-ink);
		border-color: var(--color-primary);
	}
</style>
