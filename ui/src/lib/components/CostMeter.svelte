<script lang="ts">
	// Live cost meter and its hover breakdown (TD-1006, TD-1802, TD-1706).
	//
	// Split out of TitleBar so neither file crowds the ~400-line ceiling
	// (AGENTS §6). Presentational: every figure is reduced from daemon events
	// by session-status — the UI never derives spend it wasn't given.
	import { session } from '../session-status.svelte.js';
	import { formatUsd } from '../cost-format.js';
	import { fullReadsLine } from '../full-reads.js';
	import { openUsage } from '../usage.svelte.js';
	import { states } from '../looks/parts';

	interface Props {
		/** How near the spend is to a limit the person set. The bar beside the
		 *  number shows it; where the bar has no room, the number does. */
		limit?: 'ok' | 'warning' | 'danger';
	}
	let { limit = 'ok' }: Props = $props();

	let costBreakdown = $derived(
		Object.entries(session.cost.byTier).sort((a, b) => b[1] - a[1]),
	);
	let cap = $derived(session.boundary?.spend_usd ?? 0);
	let ratio = $derived(cap > 0 ? Math.min(1, session.cost.session / cap) : 0);
	// Per-tier bars are relative to the largest tier, so the shape of the
	// spend reads at a glance even when every number is small.
	let largest = $derived(costBreakdown[0]?.[1] ?? 0);
	// TD-5458: calls to a remote model with no prices whose host reported no
	// cost count as $0, so the figure is a floor. Say so, never a silent $0.
	let unpriced = $derived(session.cost.unpriced);
	let unpricedNote = $derived(
		unpriced > 0
			? `${unpriced} ${unpriced === 1 ? 'call' : 'calls'} to ${session.cost.unpricedModels.join(', ')} not counted: no prices are set and the service reported no cost. Set prices in Settings → Models.` +
					(cap > 0 ? ' The spend cap cannot see them.' : '')
			: '',
	);

	// TD-5588: what was paid in full though the chat had sent it before, and why.
	let readAgain = $derived(fullReadsLine(session.cost.fullReads));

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
</script>

<!-- On document, so it runs before the shell's window listener sees Escape (TD-5406). -->
<svelte:document onkeydown={onWindowKeydown} />

<!-- svelte-ignore a11y_no_static_element_interactions -->
<div class="meter" data-part="cost-meter" bind:this={root} class:meter--dismissed={dismissed} data-state={dismissed ? 'dismissed' : undefined} onkeydown={onKeydown} onfocusout={onFocusout} onmouseleave={() => (dismissed = false)}>
	<button
		class="cost"
		data-part="cost-button button"
		class:cost--unpriced={unpriced > 0}
		data-state={states({ unpriced: unpriced > 0, [limit]: limit !== 'ok' })}
		type="button"
		title={unpriced > 0 ? `Cost breakdown. Not all spend is counted: ${unpricedNote}` : 'Cost breakdown'}
		aria-haspopup="true"
	>
		{formatUsd(session.cost.session)}{unpriced > 0 ? '+' : ''}
	</button>
	<div class="popover" data-part="cost-popover popover" role="group" aria-label="Cost breakdown">
		<p class="hero" data-part="cost-hero">
			<span class="hero-num" data-part="cost-hero-num">{formatUsd(session.cost.session)}{unpriced > 0 ? '+' : ''}</span>
			<span class="hero-sub" data-part="cost-hero-sub">this session{cap > 0 ? ` · ${formatUsd(cap)} cap` : ''}</span>
		</p>
		{#if cap > 0}
			<div class="bar" data-part="cost-bar meter" aria-hidden="true">
				<span class="fill" data-part="cost-fill meter-fill" style={`width: ${Math.round(ratio * 100)}%`}></span>
			</div>
		{/if}
		<dl class="rows" data-part="cost-rows pairs">
			<div class="row" data-part="cost-row"><dt>This turn</dt><dd>{formatUsd(session.cost.turn)}</dd></div>
			{#each costBreakdown as [tier, cost] (tier)}
				<div class="row row--tier" data-part="cost-row">
					<dt>{tier}</dt>
					<dd>{formatUsd(cost)}</dd>
					<dd class="tier-bar" data-part="cost-tier-bar meter" aria-hidden="true">
						<span class="tier-fill" data-part="cost-tier-fill meter-fill" style={`width: ${largest > 0 ? Math.round((cost / largest) * 100) : 0}%`}></span>
					</dd>
				</div>
			{/each}
			{#if session.cost.classifier > 0}
				<div class="row" data-part="cost-row"><dt>classifier</dt><dd>{formatUsd(session.cost.classifier)}</dd></div>
			{/if}
		</dl>
		{#if readAgain !== ''}
			<p class="read-again" data-part="cost-read-again" role="note">{readAgain}</p>
		{/if}
		{#if unpriced > 0}
			<p class="unpriced" data-part="cost-unpriced" role="note">{unpricedNote}</p>
		{/if}
		<!-- The meter is this session's running spend; the usage pane
		     (TD-1706) is the audit store's history across all of them. -->
		<button class="popover-link" data-part="cost-popover-link link-button" type="button" onclick={openUsage}>
			Usage and cost history →
		</button>
	</div>
</div>

<style>
	.meter {
		position: relative;
	}

	.cost {
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
		font-family: var(--font-mono);
		background: transparent;
		border: 0;
		padding: var(--space-1) var(--space-2);
		border-radius: var(--radius-md);
		cursor: default;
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

	.meter:hover .popover,
	.meter:focus-within .popover {
		display: block;
	}

	.meter.meter--dismissed:hover .popover,
	.meter.meter--dismissed:focus-within .popover {
		display: none;
	}

	/* The number is the point of the popover; it gets the display face. */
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

	.cost--unpriced {
		color: var(--color-warn);
	}

	.unpriced {
		margin: var(--space-2) 0 0;
		font-size: var(--text-xs);
		color: var(--color-warn);
	}

	/* A sentence: it wraps at the width the figures give the popover. */
	.read-again {
		width: 0;
		min-width: 100%;
		margin: var(--space-2) 0 0;
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		white-space: normal;
	}

	.hero-sub {
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	.bar {
		height: 4px;
		margin-bottom: var(--space-3);
		border-radius: var(--radius-bar);
		background: var(--color-hairline);
		overflow: hidden;
	}

	.fill {
		display: block;
		height: 100%;
		border-radius: var(--radius-bar);
		background: var(--color-meter);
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

	.tier-bar {
		grid-column: 1 / -1;
		height: 3px;
		border-radius: var(--radius-bar);
		background: var(--color-sunken);
		overflow: hidden;
	}

	.tier-fill {
		display: block;
		height: 100%;
		border-radius: var(--radius-bar);
		background: var(--color-ink-muted);
	}

	.popover-link {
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

	.popover-link:hover {
		color: var(--color-link-hover);
	}

	@media (max-width: 639px), (pointer: coarse) and (max-device-height: 499px) {
		.popover {
			position: fixed;
			top: auto;
			left: var(--space-4);
			right: var(--space-4);
			min-width: 0;
			white-space: normal;
		}
	}
</style>
