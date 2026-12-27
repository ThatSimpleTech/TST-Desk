<script lang="ts">
	// Title bar (TD-1006): workspace picker, grok identity, cost meter,
	// session state, and the boundary ("wall"). The model name lives in
	// the composer dropdown.
	// Presentational only — everything shown is reduced from daemon events
	// via session-status; the UI never derives a host from a slug.
	//
	// The picker and the meter own their own markup and styles in
	// WorkspacePicker/CostMeter; what stays here is the row itself.
	import { session } from '../session-status.svelte.js';
	import { chatStatus } from '../work-status.svelte.js';
	import { openSettings, settings } from '../settings.svelte.js';
	import { grok } from '../grok.svelte.js';
	import { formatUsd } from '../cost-format.js';
	import { look } from '../looks/store.svelte.js';
	import { rowTitleFull, sessions } from '../sessions.svelte.js';
	import ContextGauge from './ContextGauge.svelte';
	import CostMeter from './CostMeter.svelte';
	import CuKillSwitch from './CuKillSwitch.svelte';
	import ReadAloudStop from './ReadAloudStop.svelte';
	import WorkspacePicker from './WorkspacePicker.svelte';

	interface Props {
		/** Directory picker, injectable for tests. Defaults to the Tauri dialog plugin. */
		pickDirectory?: () => Promise<string | null>;
	}
	let { pickDirectory }: Props = $props();

	// TD-5522: what the chat is doing, from its turn. The session's own state
	// says "running" for as long as the engine is up, at rest too.
	let status = $derived(chatStatus());
	let statusTip = $derived(
		status === null
			? undefined
			: (status.state === 'waiting' || status.state === 'failed') && session.reason !== null
				? `${status.line}\n${session.reason}`
				: status.line,
	);

	// Spend against the cap, drawn as a bar so the eye reads it without
	// arithmetic. Hours and iterations stay in the tooltip: they are limits
	// nobody watches turn by turn.
	let capUsd = $derived(session.boundary?.spend_usd ?? 0);
	let capRatio = $derived(capUsd > 0 ? Math.min(1, session.cost.session / capUsd) : 0);
	let capTone = $derived(capRatio >= 1 ? 'danger' : capRatio >= 0.8 ? 'warning' : 'ok');

	// The open chat's name, for the look whose header says it.
	let chatTitle = $derived.by(() => {
		const row = sessions.rows.find((r) => r.sessionId === session.sessionId);
		return row === undefined ? null : rowTitleFull(row);
	});

	let boundaryTip = $derived(
		session.boundary === null
			? null
			: [
					`spend cap: ${session.boundary.spend_usd !== null ? formatUsd(session.boundary.spend_usd) : 'unlimited'}`,
					`wall clock: ${session.boundary.wall_clock_hours !== null ? `${session.boundary.wall_clock_hours}h` : 'unlimited'}`,
					`iterations: ${session.boundary.max_iterations !== null ? session.boundary.max_iterations : 'unlimited'}`,
					`source: ${session.boundary.source}`,
					`writable: ${session.boundary.writable_paths.join(', ')}`,
					`commands: ${session.boundary.allowed_commands.join(', ')}`,
					`network: ${typeof session.boundary.network === 'string' ? session.boundary.network : session.boundary.network.join(', ')}`,
				].join('\n'),
	);
</script>

{#snippet facts()}
	<CuKillSwitch />
	<ReadAloudStop />
	{#if settings.skipAllApprovals}
		<!-- APPROVE-05: while approvals are off it says so, everywhere. -->
		<button
			class="approvals-off"
			data-part="facts-approvals-off button"
			type="button"
			title="Every command and file change runs without asking. Open the setting."
			onclick={() => openSettings('policy')}>Approvals are off</button
		>
	{/if}

	{#if session.sessionId !== null}
		{#if (session.engine ?? settings.engine) === 'grok'}
			<span class="chip chip--active" data-part="facts-chip chip" title={settings.grokBinary ?? 'Grok Build CLI'}>grok</span>
			{#if grok.model && grok.sessionId === session.sessionId}
				<span class="chip" data-part="facts-chip chip" title="Grok model">{grok.model}</span>
			{/if}
		{/if}

		<ContextGauge />
		<CostMeter />

		<!-- Spend against the boundary's cap (the "wall") -->
		{#if session.boundary !== null && session.spendConfigured && session.boundary.spend_usd !== null}
			<span class="cap cap--{capTone}" data-part="facts-cap" data-state={capTone} title={boundaryTip ?? undefined}>
				<span class="cap-bar" data-part="facts-cap-bar meter" aria-hidden="true">
					<span class="cap-fill" data-part="facts-cap-fill meter-fill" style={`width: ${Math.round(capRatio * 100)}%`}></span>
				</span>
				<span class="cap-text" data-part="facts-cap-text">of {formatUsd(session.boundary.spend_usd)}</span>
			</span>
		{/if}

		<!-- One status (TD-5522): nothing at all in a chat where nothing ran. -->
		{#if status !== null}
			<span class="indicator indicator--{status.tone}" data-part="facts-status" data-state={status.state} title={statusTip}>
				<span class="dot" data-part="facts-dot dot" aria-hidden="true"></span>
				<span>{status.label}</span>
				{#if status.step !== ''}<span class="step" data-part="facts-status-step">{status.step}</span>{/if}
			</span>
		{/if}
	{/if}
{/snippet}

{#if look.current === 'modern'}
	<!-- Modern (TD-5567) says where you are first, folder and chat, and keeps
	     the facts a line of their own that can go elsewhere. -->
	<div class="where" data-part="facts-where">
		<WorkspacePicker {pickDirectory} />
		{#if chatTitle !== null}<span class="chat-title" data-part="facts-chat" title={chatTitle}>{chatTitle}</span>{/if}
	</div>
	<div class="titlebar" data-part="facts">
		{@render facts()}
	</div>
{:else}
	<div class="titlebar" data-part="facts">
		<WorkspacePicker {pickDirectory} />
		{@render facts()}
	</div>
{/if}

<style>
	.where {
		display: flex;
		align-items: center;
		min-width: 0;
	}

	.chat-title {
		min-width: 0;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.approvals-off {
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-err);
		background: transparent;
		border: 1px solid var(--color-err);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.titlebar {
		display: flex;
		align-items: center;
		gap: var(--space-3);
		min-width: 0;
	}

	.chip {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-ink-secondary);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-2);
	}

	.chip--active {
		color: var(--color-on-selected);
		background: var(--color-selected);
		border-color: var(--color-selected);
	}

	.indicator {
		display: inline-flex;
		align-items: center;
		gap: var(--space-2);
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
		white-space: nowrap;
	}

	.indicator .dot {
		width: var(--dot-size);
		height: var(--dot-size);
		border-radius: var(--radius-dot);
		background: var(--color-ink-muted);
	}

	.indicator .step {
		min-width: 0;
		max-width: 40ch;
		overflow: hidden;
		text-overflow: ellipsis;
		font-weight: normal;
		color: var(--color-ink-secondary);
	}

	.indicator--info .dot { background: var(--color-live); }
	.indicator--warning .dot { background: var(--color-warn); }
	.indicator--danger .dot { background: var(--color-err); }
	.indicator--success .dot { background: var(--color-ok); }

	.cap {
		display: inline-flex;
		align-items: center;
		gap: var(--space-2);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		white-space: nowrap;
	}

	.cap-bar {
		display: block;
		width: 64px;
		height: 4px;
		border-radius: var(--radius-bar);
		background: var(--color-hairline);
		overflow: hidden;
	}

	.cap-fill {
		display: block;
		height: 100%;
		border-radius: var(--radius-bar);
		background: var(--color-meter);
		transition: width var(--transition-base);
	}

	.cap--warning .cap-fill { background: var(--color-warn); }
	.cap--danger .cap-fill { background: var(--color-err); }

	/* A phone on its side: one row, and the line under the chat says the step. */
	@media (pointer: coarse) and (max-device-height: 499px) and (min-width: 780px) {
		.indicator .step {
			display: none;
		}
	}
</style>
