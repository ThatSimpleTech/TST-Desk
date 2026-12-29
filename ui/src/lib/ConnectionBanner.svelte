<script lang="ts">
	import { ws, daemon, pairAgain, remoteAttach } from './connection-status.svelte.js';
	import {
		bannerLabel,
		bannerOffersEngineStart,
		bannerOffersPairAgain,
		bannerTone,
		SHARED_IS_QUIET,
	} from './connection-banner';
	import { engine, startEngineAgain } from './engine-watch.svelte.js';
	import { isTauri } from './open-file';
	import { states } from './looks/parts';

	// Presentational only: both values come straight from the store, which
	// reads them from the host event and the real socket (AGENTS §6 — the UI
	// never derives truth it wasn't given). Copy lives in connection-banner.ts.
	// TD-5014: a phone retrying its saved computer names it, says when it
	// can't reach it (with "Pair again", which forgets nothing), and shows a
	// handshake note such as the computer not reading its devices.
	const phone = !isTauri();
	let remote = $derived(
		phone ? { unreachable: remoteAttach.unreachable, note: remoteAttach.note } : {},
	);
	// TD-5583: an engine on this computer that is silent or does not stay up.
	let here = $derived(phone ? {} : { restart: daemon.restart, quiet: engine.quiet, shared: daemon.shared });
	let label = $derived(
		bannerLabel(ws.state, daemon.state, phone ? remoteAttach.desktopName : null, remote, here),
	);
	let tone = $derived(bannerTone(ws.state, daemon.state, remote, here));
	let offerPairAgain = $derived(phone && bannerOffersPairAgain(ws.state, remote));
	let offerEngineStart = $derived(bannerOffersEngineStart(daemon.state, here));

	// Connected is the normal state and shows nothing at all: a healthy
	// socket is not news, and a permanent green dot only teaches the eye to
	// stop looking. Every other state reads out loud as a labelled pill in
	// this same spot, so the header changes exactly when something is wrong.
	// The live region stays mounted either way, so assistive tech hears the
	// transition in both directions.
	let quiet = $derived(ws.state === 'connected' && !engine.quiet);

	let hint = $derived(
		daemon.state === 'crashed' && daemon.restart > 0
			? `${label} · restarted ${daemon.restart}×`
			: label === 'Couldn’t start the daemon'
				? 'The daemon started but the window never attached. Quit and reopen the app.'
				: label === SHARED_IS_QUIET
					? 'Two TST Desks are open and share one engine. Start it again in the one opened first: agents may be working in it.'
					: label,
	);
</script>

<span class="status" data-part="connection" class:visually-hidden={quiet} role="status">
	{#if quiet}
		{label}
	{:else}
		<span
			class="banner banner--{tone}"
			data-part="connection-pill"
			class:banner--note={phone && remoteAttach.note !== null}
			data-state={states({ [tone]: true, note: phone && remoteAttach.note !== null })}
			title={hint}
		>
			<span class="dot" data-part="connection-dot dot" aria-hidden="true"></span>
			<span class="label" data-part="connection-label">{label}</span>
		</span>
	{/if}
</span>
{#if offerPairAgain}
	<button class="pair-again" data-part="connection-pair-again link-button" type="button" onclick={pairAgain}>Pair again</button>
{/if}
{#if offerEngineStart}
	<!-- The same part as "Pair again": the looks place and draw both alike. -->
	<button class="pair-again" data-part="connection-pair-again link-button" type="button" onclick={startEngineAgain}>Start the engine again</button>
{/if}

<style>
	.status {
		display: inline-flex;
		align-items: center;
	}

	/* Out of the header's flex flow while connected, so the wordmark and the
	   title bar close up with no phantom gap; still in the accessibility
	   tree, so the state change is announced. */
	.visually-hidden {
		position: absolute;
		width: 1px;
		height: 1px;
		margin: -1px;
		padding: 0;
		border: 0;
		overflow: hidden;
		clip: rect(0 0 0 0);
		clip-path: inset(50%);
		white-space: nowrap;
	}

	.banner {
		display: inline-flex;
		align-items: center;
		gap: var(--space-2);
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
		background: var(--color-sunken);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: default;
		animation: rise var(--dur-enter) var(--ease-out);
	}

	.dot {
		width: var(--dot-size);
		height: var(--dot-size);
		border-radius: var(--radius-dot);
		background: var(--color-ink-muted);
		flex-shrink: 0;
	}

	.banner--warning .dot {
		background: var(--color-warn);
	}

	.banner--info .dot {
		background: var(--color-live);
	}

	.label {
		white-space: nowrap;
	}

	/* A handshake note is a sentence; let it wrap on a narrow phone header. */
	.banner--note {
		border-radius: var(--radius-md);
	}

	.banner--note .label {
		white-space: normal;
	}

	.pair-again {
		margin-left: var(--space-2);
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-link);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}
</style>
