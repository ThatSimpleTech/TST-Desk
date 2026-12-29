<script lang="ts">
	// "A first version is ready" (TD-5601): once in a job, when the app starts
	// to check it. The person can look at it already, and may take it as it is.
	import { chat, goodEnough } from '../../chat-store.svelte.js';
	import { ws } from '../../connection-status.svelte.js';
	import { canSend } from '../../chat-store';
	import { sessionMachineUp } from '../../machines.svelte.js';
	import { FIRST_VERSION } from '../../todo-loop';
	import ResultFile from './ResultFile.svelte';

	let { path }: { path: string } = $props();
	const sendable = $derived(canSend(chat.sessionId, ws.state, sessionMachineUp(chat.sessionId)));
	let pressed = $state(false);

	function stop(): void {
		pressed = goodEnough();
	}
</script>

<div class="first" data-part="first-version" role="note" aria-label={FIRST_VERSION}>
	<p class="title" data-part="first-version-title title">{FIRST_VERSION}</p>
	<p class="line" data-part="first-version-line">It is still being checked.</p>
	<ResultFile {path} />
	<button type="button" class="stop" data-part="first-version-stop" disabled={!sendable || pressed} onclick={stop}>Good enough, stop here</button>
</div>

<style>
	.first {
		margin: var(--space-3) 0 var(--space-1);
		padding: var(--space-2) var(--space-3);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		background: var(--color-lifted);
		font-size: var(--text-sm);
		color: var(--color-ink);
	}
	p {
		margin: 0;
	}
	.title {
		font-weight: var(--weight-semibold);
	}
	.line {
		margin-top: 2px;
		font-size: var(--text-base);
	}
	.stop {
		display: block;
		margin-top: var(--space-1);
		padding: var(--space-1) 0;
		border: 0;
		background: none;
		color: var(--color-ink-secondary);
		font: inherit;
		text-decoration: underline;
		text-underline-offset: 3px;
		cursor: pointer;
	}
	.stop:disabled {
		cursor: default;
		opacity: 0.5;
	}
</style>
