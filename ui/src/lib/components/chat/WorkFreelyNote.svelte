<script lang="ts">
	// What a chat that works freely does, said once under the message box
	// (TD-5586). It goes with its button, with another chat, and with "Ask me".
	import { FREE_LINE } from "../../chat-permissions";
	import { closeFirstFree, firstFree } from "../../chat-permissions.svelte.js";
	import { session } from "../../session-status.svelte.js";

	const said = $derived(
		firstFree.sessionId !== null &&
			firstFree.sessionId === session.sessionId &&
			session.permissions === "free",
	);
</script>

{#if said}
	<p class="line" data-part="composer-offer composer-free" role="status">
		{FREE_LINE}
		<button type="button" data-part="composer-offer-attach link-button" onclick={closeFirstFree}>OK</button>
	</p>
{/if}

<style>
	.line {
		margin: 0;
		padding-top: var(--space-2);
		font-size: var(--text-xs);
		text-align: center;
		color: var(--color-ink-secondary);
	}

	.line button {
		padding: 0;
		font: inherit;
		color: var(--color-link);
		text-decoration: underline;
		background: none;
		border: 0;
		cursor: pointer;
	}
</style>
