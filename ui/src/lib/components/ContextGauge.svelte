<script lang="ts">
	// Context gauge (TD-5109): how full the window is for the next model
	// call, and a way to compact now.
	//
	// Presentational like CostMeter: every figure is the daemon's last
	// context_usage. Hidden until the loop has measured a request, so a
	// Grok session (which never sends one) shows nothing.
	import { session } from '../session-status.svelte.js';
	import { chat, requestCompact } from '../chat-store.svelte.js';
	import { showCancel } from '../chat-store';
	import { formatTokens, gaugeLabel, gaugeLevel, gaugePercent, gaugeTierLine, gaugeWindow } from '../context-gauge';
	import { narrowMediaQuery } from '../layout-mode';
	import { states } from '../looks/parts';

	interface Props {
		/** In the line at the foot. There the window's size is a part of its own:
		 *  a phone may have no room for it (foot-fit.ts). */
		foot?: boolean;
	}
	let { foot = false }: Props = $props();

	let reading = $derived(session.context);
	let level = $derived(reading === null ? 'ok' : gaugeLevel(reading));
	let percent = $derived(reading === null ? 0 : gaugePercent(reading));
	// Where auto-compaction triggers, as a tick on the wide bar.
	let compactMark = $derived(
		reading === null || reading.context_window <= 0
			? 0
			: Math.min(100, Math.round((reading.compact_at / reading.context_window) * 100)),
	);
	// TD-5120: the reading names its own model, a backup's included.
	let tierLine = $derived(reading === null ? '' : gaugeTierLine(reading, session.modelSlugs));
	let onBackup = $derived(reading !== null && reading.fallback > 0);
	let busy = $derived(showCancel(chat.turnState));

	// Escape closes the popover and goes no further (TD-5406, A11Y-03, WCAG
	// 1.4.13): it shows on hover and focus, so "closed" lasts until the
	// pointer leaves or focus moves out.
	let dismissed = $state(false);
	function onKeydown(event: KeyboardEvent): void {
		if (event.key !== 'Escape' || dismissed) return;
		dismissed = true;
		event.preventDefault();
		event.stopPropagation();
	}
	// A popover open from hover alone is closed by Escape too, wherever focus
	// is (review of TD-5406, WCAG 1.4.13).
	let root: HTMLElement | null = $state(null);
	function onWindowKeydown(event: KeyboardEvent): void {
		if (event.key !== 'Escape' || dismissed || event.defaultPrevented) return;
		if (root == null || !root.matches(':hover')) return;
		dismissed = true;
		event.preventDefault();
	}
	function onFocusout(event: FocusEvent): void {
		const next = event.relatedTarget;
		if (!(next instanceof Node) || !(event.currentTarget as Node).contains(next)) dismissed = false;
	}
	// On a phone the gauge can land anywhere in the header's wrapped second
	// row, so the popover is placed against the screen, not the gauge: a margin
	// in from each side, just below the gauge, measured as it opens.
	let popTop: number | null = $state(null);
	function place(): void {
		if (root === null || typeof window.matchMedia !== 'function' || !window.matchMedia(narrowMediaQuery()).matches) {
			popTop = null;
			return;
		}
		popTop = Math.round(root.getBoundingClientRect().bottom);
	}
	// Measured again when the window crosses the phone width or is resized,
	// so a popover left open (a rotated phone, a narrowed window) never keeps
	// a stale top or none at all.
	$effect(() => {
		if (typeof window.matchMedia !== 'function') return;
		const narrow = window.matchMedia(narrowMediaQuery());
		narrow.addEventListener('change', place);
		window.addEventListener('resize', place);
		return () => {
			narrow.removeEventListener('change', place);
			window.removeEventListener('resize', place);
		};
	});
</script>

<!-- On document, so it runs before the shell's window listener sees Escape (TD-5406). -->
<svelte:document onkeydown={onWindowKeydown} />

{#if reading !== null}
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div class="gauge gauge--{level}" data-part="context-gauge" class:gauge--backup={onBackup} bind:this={root} class:gauge--dismissed={dismissed} data-state={states({ [level]: true, backup: onBackup, dismissed })} onkeydown={onKeydown} onfocusout={onFocusout} onmouseleave={() => (dismissed = false)} onpointerenter={place} onfocusin={place}>
		<button class="label" data-part="context-button button" type="button" title="Context window" aria-label={foot ? gaugeLabel(reading) : undefined} aria-haspopup="true">
			<span class="bar" data-part="context-bar meter" aria-hidden="true">
				<span class="fill" data-part="context-fill meter-fill" style={`width: ${percent}%`}></span>
			</span>
			{#if foot}<span data-part="context-number">{formatTokens(reading.used_tokens)}<span data-part="context-window">{gaugeWindow(reading)}</span></span>{:else}{gaugeLabel(reading)}{/if}
		</button>
		<div class="popover" data-part="context-popover popover" role="group" aria-label="Context window" style={popTop === null ? undefined : `top: ${popTop}px`}>
			<p class="hero" data-part="context-hero">
				<span class="hero-num" data-part="context-hero-num">{percent}%</span>
				<span class="hero-sub" data-part="context-hero-sub">of the {formatTokens(reading.context_window)} window</span>
			</p>
			<div class="bar bar--wide" data-part="context-bar meter" aria-hidden="true">
				<span class="fill" data-part="context-fill meter-fill" style={`width: ${percent}%`}></span>
				<span class="mark" data-part="context-mark" style={`left: ${compactMark}%`}></span>
			</div>
			<dl class="rows" data-part="context-rows pairs">
				<div class="row" data-part="context-row">
					<dt>Next request</dt>
					<dd>{reading.used_tokens.toLocaleString()} tokens</dd>
				</div>
				<div class="row" data-part="context-row">
					<dt>Compacts by itself at</dt>
					<dd>{reading.compact_at.toLocaleString()}</dd>
				</div>
				<div class="row" data-part="context-row">
					<dt>Tier</dt>
					<dd>{tierLine}</dd>
				</div>
			</dl>
			{#if onBackup}
				<p class="hint hint--backup" data-part="context-hint hint">
					The tier's own endpoint failed this turn, so these figures are the backup's. The next
					turn tries the tier's own model first.
				</p>
			{/if}
			<button
				class="popover-action"
				data-part="context-popover-action link-button"
				type="button"
				disabled={busy}
				title={busy ? 'Wait for the turn to finish, or stop it' : undefined}
				onclick={() => requestCompact()}
			>
				Compact now
			</button>
			<p class="hint" data-part="context-hint hint">Or type <code>/compact</code> and what to keep.</p>
		</div>
	</div>
{/if}

<style>
	.gauge {
		position: relative;
	}

	.label {
		display: inline-flex;
		align-items: center;
		gap: var(--space-2);
		font-size: var(--text-xs);
		font-family: var(--font-mono);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 0;
		padding: var(--space-1) var(--space-2);
		border-radius: var(--radius-md);
		cursor: default;
		white-space: nowrap;
	}

	.bar {
		position: relative;
		display: block;
		width: 40px;
		height: 4px;
		border-radius: var(--radius-bar);
		background: var(--color-hairline);
		overflow: hidden;
	}

	.bar--wide {
		width: auto;
		margin-bottom: var(--space-3);
		overflow: visible;
	}

	.fill {
		display: block;
		height: 100%;
		border-radius: var(--radius-bar);
		background: var(--color-meter);
		transition: width var(--transition-base);
	}

	.gauge--near .fill {
		background: var(--color-warn);
	}

	.gauge--over .fill {
		background: var(--color-err);
	}

	.mark {
		position: absolute;
		top: -3px;
		width: 2px;
		height: 10px;
		margin-left: -1px;
		background: var(--color-ink-muted);
	}

	.popover {
		display: none;
		position: absolute;
		top: 100%;
		right: 0;
		z-index: 10;
		min-width: 15rem;
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		box-shadow: var(--shadow-lg);
		padding: var(--space-3);
		white-space: nowrap;
		animation: rise var(--dur-enter) var(--ease-out);
	}

	/* On a phone the header's second row wraps (AppShell, TD-5109), so the
	   gauge is not always at its start: the popover is fixed to the screen, a
	   margin in from each side, below the gauge (top set by place()). Keep in
	   sync with NARROW_VIEWPORT_PX. */
	@media (max-width: 639px), (pointer: coarse) and (max-device-height: 499px) {
		.popover {
			position: fixed;
			left: var(--space-4);
			right: var(--space-4);
			min-width: 0;
			white-space: normal;
		}
	}

	.gauge:hover .popover,
	.gauge:focus-within .popover {
		display: block;
	}

	.gauge.gauge--dismissed:hover .popover,
	.gauge.gauge--dismissed:focus-within .popover {
		display: none;
	}

	.hero {
		display: flex;
		align-items: baseline;
		gap: var(--space-2);
		margin: 0 0 var(--space-2);
	}

	.hero-num {
		font-family: var(--font-display);
		font-size: var(--text-xl);
		font-weight: var(--weight-display);
		letter-spacing: var(--tracking-display);
		color: var(--color-ink);
	}

	.hero-sub {
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	.rows {
		margin: 0;
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		font-size: var(--text-xs);
	}

	.row {
		display: grid;
		grid-template-columns: 1fr auto;
		column-gap: var(--space-4);
		align-items: baseline;
	}

	.row dt {
		color: var(--color-ink-secondary);
	}

	.row dd {
		margin: 0;
		font-family: var(--font-mono);
		color: var(--color-ink);
	}

	.popover-action {
		display: block;
		width: 100%;
		margin-top: var(--space-3);
		padding-top: var(--space-2);
		border: 0;
		border-top: var(--border-width) solid var(--color-hairline);
		background: transparent;
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		color: var(--color-link);
		text-align: left;
		cursor: pointer;
	}

	.popover-action:hover:not(:disabled) {
		color: var(--color-link-hover);
	}

	.popover-action:disabled {
		color: var(--color-ink-muted);
		cursor: not-allowed;
	}

	.hint {
		margin: var(--space-1) 0 0;
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	/* TD-5120: a backup answered this turn. The popover is nowrap for its
	   figures; this sentence wraps at the popover's own width. */
	.hint--backup {
		white-space: normal;
		max-width: 15rem;
		margin-bottom: var(--space-2);
	}

	.gauge--backup .label {
		color: var(--color-warn);
	}
</style>
