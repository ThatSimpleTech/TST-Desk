<script lang="ts">
	// Title-bar computer-use kill-switch (TD-3404). Presentational: the
	// latch is whatever `cu_kill_state` last said. Clicking sends
	// `set_cu_kill`; the daemon is the owner.
	//
	// TD-5015: the latch is this computer's. While the window follows a
	// session on another computer it is disabled, so it never reads as
	// stopping that computer's pointer.
	//
	// CU-01: with "Enable computer use" Off (or a damaged policy, which the
	// daemon reads as Off) there is nothing to stop, so the control says so
	// instead of offering a live-looking Stop.
	//
	// When the person stopped it by taking over (their own mouse or keys, or
	// Escape twice), one short line beside the button says so.
	import { cuKill, setCuKill, stopReasonText } from '../cu-kill.svelte.js';
	import { followingRemoteSession } from '../session-status.svelte.js';
	import { onePane } from '../layout-mode';
	import { settings } from '../settings.svelte.js';
	import Icon from './Icon.svelte';

	interface Props {
		/** In the line at the foot. A phone has no room there for the sentence, so
		 *  the word itself says that the app paused by itself (TD-5567). */
		foot?: boolean;
	}
	let { foot = false }: Props = $props();

	let remote = $derived(followingRemoteSession());
	let off = $derived(!remote && !cuKill.killed && (!settings.cuEnabled || !!settings.cuPolicyDamaged));
	let reasonText = $derived(cuKill.killed ? stopReasonText(cuKill.reason) : null);
	let label = $derived(
		off ? 'Computer use is off' : cuKill.killed ? 'Resume computer use' : 'Stop computer use',
	);
	let word = $derived(
		!cuKill.killed
			? 'Stop computer use'
			: foot && cuKill.reason === 'paused' && onePane()
				? 'Computer use paused'
				: 'Computer use stopped',
	);
	let title = $derived(
		remote
			? 'Stops computer use on this computer only. This session runs on another computer.'
			: off
				? 'Computer use is off in Settings → Computer use. The agent cannot take screenshots or use the desktop or browser tools.'
				: cuKill.killed
					? 'Computer use is stopped, screenshots included. Click to resume.'
					: 'Stop all computer-use actuation immediately (⌘.)',
	);
</script>

{#if !off}
	<button
		class="kill"
		data-part="screen-stop button"
		class:kill--engaged={cuKill.killed}
		data-state={cuKill.killed ? 'engaged' : undefined}
		type="button"
		aria-pressed={cuKill.killed}
		aria-label={label}
		disabled={remote}
		{title}
		onclick={() => setCuKill(!cuKill.killed)}
	>
		<Icon name="stop" size={12} />
		<span data-part="screen-stop-word">{word}</span>
	</button>
	{#if reasonText}
		<span class="kill-reason" data-part="screen-stop-reason" role="status" title={reasonText}>{reasonText}</span>
	{/if}
{/if}

<style>
	.kill {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-2);
		cursor: pointer;
		white-space: nowrap;
		transition: border-color var(--transition-fast), color var(--transition-fast),
			background var(--transition-fast);
	}

	.kill:hover:not(:disabled) {
		border-color: var(--color-err);
		color: var(--color-err);
	}

	.kill:disabled {
		cursor: default;
		color: var(--color-ink-muted);
	}

	.kill--engaged {
		color: var(--color-err);
		border-color: var(--color-err);
		background: color-mix(in srgb, var(--color-err) 12%, transparent);
	}

	.kill--engaged:hover:not(:disabled) {
		background: color-mix(in srgb, var(--color-err) 20%, transparent);
	}

	.kill-reason {
		min-width: 0;
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}
</style>
