<script lang="ts">
	// Beside a button that starts unattended work (TD-5507): says when no
	// alert channel is on, and opens the one the window can set up, which has
	// its own "Send test email". It never holds the start back.
	import { sendToDaemon } from '../connection-status.svelte.js';
	import { openSettings, settings } from '../settings.svelte.js';

	// null is an engine that did not say, so there is nothing to tell.
	let none = $derived(settings.alertChannels !== null && settings.alertChannels.length === 0);

	// A mail sign-in answers with its own event, not setup_state, so the last
	// answer can be old. Ask again when the note appears and when Settings
	// closes over it. `none` is a boolean, so an unchanged answer asks nothing.
	$effect(() => {
		if (none && !settings.open) sendToDaemon({ type: 'get_setup_state' });
	});
</script>

{#if none}
	<p class="alert-note" data-part="alert-note">
		No alert channel is on, so nothing reaches you when this pauses, asks a question or stops
		while you are away.
		<button data-part="link-button" type="button" onclick={() => openSettings('email')}
			>Set up email and send a test message</button
		>
	</p>
{/if}

<style>
	.alert-note {
		margin: 0;
		font-size: var(--text-xs);
		line-height: 1.5;
		color: var(--color-ink-secondary);
	}

	button {
		border: none;
		background: none;
		padding: 0;
		font: inherit;
		color: var(--color-link);
		text-decoration: underline;
		cursor: pointer;
	}
</style>
