<script lang="ts">
	// The way in when there is no folder yet (TD-5567, Modern and Retro): the
	// same choice of a folder that "+" and the folder's menu open. That is the
	// desktop app's own dialog, so the caller shows this only there.
	import { ws } from '../connection-status.svelte.js';
	import { chooseFolder } from '../sessions.svelte.js';
</script>

<button class="open" data-part="open-folder button button-primary" type="button" disabled={ws.state !== 'connected'} onclick={() => chooseFolder()}>
	Open a folder…
</button>

<style>
	.open {
		padding: var(--space-2) var(--space-4);
		border: var(--border-width) solid transparent;
		border-radius: var(--radius-md);
		background: var(--color-primary);
		color: var(--color-on-primary);
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		cursor: pointer;
	}

	.open:hover:not(:disabled) {
		background: var(--color-primary-hover);
	}

	.open:disabled {
		opacity: 0.5;
		cursor: default;
	}
</style>
