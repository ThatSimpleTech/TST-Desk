<script lang="ts">
	// CHAT-01: say that this start did not reopen the last chat, and how to
	// leave safe start (pick a chat). It decides nothing.
	import { chat } from '../chat-store.svelte.js';
	import { endSafeStart, safeStart } from '../safe-start.svelte.js';

	let dismissed = $state(false);

	// A chat is open, however it was opened (a click, ⌘1…9, a search): safe
	// start has done its job. The packaged check found the notice still up
	// after ⌘1, since only a later session list used to end it.
	$effect(() => {
		if (chat.sessionId !== null && safeStart.active) endSafeStart();
	});
</script>

{#if safeStart.active && !dismissed && chat.sessionId === null}
	<div class="safe" data-part="safe-start notice" role="status">
		<span>Safe start: your last chat was not reopened. Pick a chat to open it.</span>
		<button type="button" class="dismiss" data-part="safe-start-dismiss icon-button" onclick={() => (dismissed = true)}>Dismiss</button>
	</div>
{/if}

<style>
	.safe {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
		padding: var(--space-2) var(--space-4);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-lifted);
		border-bottom: var(--border-width) solid var(--color-hairline);
		flex-shrink: 0;
	}

	.dismiss {
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}
</style>
