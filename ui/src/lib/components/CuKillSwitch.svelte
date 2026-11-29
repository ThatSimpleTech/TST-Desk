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
	import { cuKill, setCuKill } from '../cu-kill.svelte.js';
	import { followingRemoteSession } from '../session-status.svelte.js';
	import { settings } from '../settings.svelte.js';
	import Icon from './Icon.svelte';

	let remote = $derived(followingRemoteSession());
	let off = $derived(!remote && !cuKill.killed && (!settings.cuEnabled || !!settings.cuPolicyDamaged));
	let label = $derived(
		off ? 'Computer use is off' : cuKill.killed ? 'Resume computer use' : 'Stop computer use',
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

<button
	class="kill"
	class:kill--engaged={cuKill.killed}
	class:kill--off={off}
	type="button"
	aria-pressed={off ? undefined : cuKill.killed}
	aria-label={label}
	aria-disabled={off ? 'true' : undefined}
	aria-describedby={off ? 'cu-off-why' : undefined}
	disabled={remote}
	title={off ? undefined : title}
	onclick={() => {
		// Off: nothing to stop. Still focusable, so the reason can be read.
		if (!off) setCuKill(!cuKill.killed);
	}}
>
	<Icon name="stop" size={12} />
	{off ? 'CU off' : cuKill.killed ? 'CU stopped' : 'Stop CU'}
</button>
{#if off}
	<span id="cu-off-why" class="visually-hidden">{title}</span>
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
		border-radius: var(--radius-full);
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

	.kill--off {
		border-style: dashed;
		cursor: default;
		color: var(--color-ink-muted);
	}

	.kill--off:hover {
		border-color: var(--color-hairline);
		color: var(--color-ink-muted);
	}

	.visually-hidden {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
		white-space: nowrap;
	}

	.kill--engaged {
		color: var(--color-err);
		border-color: var(--color-err);
		background: color-mix(in srgb, var(--color-err) 12%, transparent);
	}

	.kill--engaged:hover:not(:disabled) {
		background: color-mix(in srgb, var(--color-err) 20%, transparent);
	}
</style>
