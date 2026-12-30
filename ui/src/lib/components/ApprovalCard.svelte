<script lang="ts">
	import { hasHidden, reveal } from '../reveal';
	// Approval card (TD-1007): the pending tool call, its classification and
	// reason, and the Approve/Deny actions. Presentational — decisions come
	// from approval.ts and the store; this just renders and forwards clicks.
	// A new card never takes focus and never decides on the tail of the last
	// gesture (INTERACT-02, APPROVE-01): it is announced, it is inert for
	// ARM_MS, Ctrl/⌘+Enter approves and Esc denies from inside it.
	import { onMount, untrack } from 'svelte';
	import {
		ARM_MS,
		REARM_MS,
		armAt,
		cardKey,
		clickDecides,
		disarm,
		newArming,
		notePress,
		type Place
	} from '../approval-arming';
	import Icon from './Icon.svelte';
	import {
		ALLOW_TOOL_OFFER,
		alwaysAllowLabel,
		alwaysAllowOffer,
		approvalShown,
		callParts,
		diffHeadline,
		isAlwaysAllowable,
		isDangerous,
		isToolAllowable,
		workerLine
	} from '../approval';
	import { isBridged } from '../bridged-id';
	import { cardAnswer, markOf } from '../card-answers';
	import { alwaysAllow, alwaysAllowTool, approve, canDecide, deny } from '../approval-store.svelte.js';
	import { approvalWaitCopy } from '../machines';
	import { above } from '../chat-permissions.svelte.js';
	import { machineNameFor } from '../machines.svelte.js';
	import { classifyDiffLine, diffLines } from '../entry-view';
	import type { PendingApproval } from '../approval';
	import { KeyHints } from '../key-hints.svelte.js';
	import { states } from '../looks/parts';
	import { look } from '../looks/store.svelte.js';
	import { APPROVALS, isFolded, takePlace, unfold } from '../proposal-fold.svelte.js';
	import { REDACTED } from '../redact';
	import { UnseenLines } from '../unseen-lines.svelte.js';
	import CardSign from './CardSign.svelte';
	import ProposalLine from './ProposalLine.svelte';

	interface Props {
		approval: PendingApproval;
		/** Whose chat this is, "title · folder" (JOURNEY2-10). */
		chat?: string;
		/** Which one it is when several wait, "1 of 3". Classic does not say it. */
		count?: string;
	}

	let { approval, chat = '', count = '' }: Props = $props();

	let where = $derived(look.current === 'classic' ? chat : [count, chat].filter(Boolean).join(' · '));

	let dangerous = $derived(isDangerous(approval));
	let alwaysAllowable = $derived(isAlwaysAllowable(approval));
	// TD-5586: from a phone only with the computer's permission, as for the
	// switch, and never for another computer's chat: neither engine takes it.
	let toolAllowable = $derived(isToolAllowable(approval) && above().mayFree && !isBridged(approval.sessionId));
	let ruleLabel = $derived(alwaysAllowLabel(approval));
	let offer = $derived(alwaysAllowOffer(approval, toolAllowable));
	// TD-5015: another computer's call waits for that computer to be reachable.
	let waiting = $derived(canDecide(approval) ? null : approvalWaitCopy(machineNameFor(approval.sessionId) ?? ''));
	function answerFor(a: PendingApproval) {
		return cardAnswer(
			a.sessionId,
			`approval:${a.toolCallId}`,
			approvalShown(a),
			{ note: '', scope: null as 'call' | 'tool' | null },
		);
	}
	// What was typed and ticked is kept: the card goes with its view and its chat.
	let kept = $state.raw(untrack(() => answerFor(approval)));
	let shownMark = untrack(() => markOf(approvalShown(approval)));
	let note = $state(untrack(() => kept.was?.note ?? ''));
	// "Always allow" is a scope on the approval, not a third verb: ticking it
	// turns Approve into the rule-writing form of itself. A tool from outside
	// has two scopes, this call and the whole tool (TD-5586); one holds.
	let scope = $state<'call' | 'tool' | null>(untrack(() => kept.was?.scope ?? null));
	$effect(() => kept.keep(note !== '' || scope !== null ? { note, scope } : null));
	let remember = $derived((scope === 'call' && alwaysAllowable) || (scope === 'tool' && toolAllowable));
	let cardEl: HTMLElement | undefined;
	let arming = $state(untrack(() => ((approval.revision ?? 0) > 0 ? disarm() : newArming())));
	let pointerDown = false;
	let stalePress = false;
	const keys = new KeyHints();
	const mac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform);
	const chord = mac ? '⌘⏎' : 'Ctrl ⏎';

	// Several cards share one place: while another kind is open, every request is
	// a line with its mark and its title.
	untrack(() =>
		takePlace({ kind: 'approval', id: APPROVALS, card: () => cardEl, touched: () => note !== '' || remember }),
	);
	let folded = $derived(isFolded(APPROVALS));

	let armTimer: ReturnType<typeof setTimeout> | null = null;
	// The live region is on the page before its text, so it is read.
	let announced = $state(false);

	// Its place in the bar, not on screen: scrolling the bar or the window
	// moves every card and is not a card sliding under the pointer.
	function place(): Place | null {
		if (!cardEl) return null;
		return { x: cardEl.offsetLeft, y: cardEl.offsetTop };
	}

	function armLater(delay = ARM_MS): void {
		if (armTimer) clearTimeout(armTimer);
		armTimer = setTimeout(() => (arming = armAt(arming, place())), delay);
	}

	// If a caller updates the `approval` prop in place without remounting, reset
	// per-card state and re-arm so what was typed/ticked for the old call never
	// carries over to the new one.
	$effect.pre(() => {
		const nextMark = markOf(approvalShown(approval));
		if (nextMark === shownMark) return;
		untrack(() => {
			shownMark = nextMark;
			kept = answerFor(approval);
			note = kept.was?.note ?? '';
			scope = kept.was?.scope ?? null;
			if (pointerDown) {
				stalePress = true;
				pointerDown = false;
			}
			arming = disarm();
			armLater(REARM_MS);
		});
	});

	onMount(() => {
		announced = true;
		armLater(arming.armed ? ARM_MS : REARM_MS);
		return () => {
			if (armTimer) clearTimeout(armTimer);
		};
	});

	function press(): void {
		const before = arming.armed;
		arming = notePress(arming, place());
		if (arming.armed) {
			pointerDown = true;
			stalePress = false;
		}
		// INTERACT-02: it moved under the pointer since it armed; arm again
		// in its new place, so only a press made after that decides.
		if (before && !arming.armed) armLater();
	}

	function clicked(event: MouseEvent, act: () => void): void {
		pointerDown = false;
		if (event.detail > 0 && stalePress) {
			stalePress = false;
			return;
		}
		if (!clickDecides(arming, event.detail)) return;
		arming = { ...arming, pressed: false };
		act();
	}

	let { diff, lead, rest } = $derived(callParts(approval));
	// RENDERSEC-02: shown as it will run, with nothing hidden or reordered.
	let summary = $derived(reveal(approval.summary));
	let raw = $derived(JSON.stringify(approval.arguments ?? null) + approval.summary);
	let hidden = $derived(hasHidden(raw));
	// The daemon took it out of what is shown, not out of what runs.
	let secret = $derived((raw + (diff ?? '')).includes(REDACTED));
	let named = $derived(diff === null && (lead?.key === 'command' || lead?.key === 'cmd') ? 'command' : 'call');
	const unseen = new UnseenLines();
	// A command stands whole in its own box. Of any other call the title may hold
	// all there is to read, such as a mail with its text.
	const title = new UnseenLines();
	let toScroll = $derived(unseen.count + title.count);

	function decide(): void {
		if (scope === 'tool' && toolAllowable) alwaysAllowTool(approval);
		else if (scope === 'call' && alwaysAllowable) alwaysAllow(approval);
		else approve(approval);
	}

	function onFocusin(event: FocusEvent & { currentTarget: HTMLElement }): void {
		keys.focusin(event);
		// "Review" and the tray bring the person to the card itself, not to its line.
		if (folded && event.target === cardEl) void unfold(APPROVALS, cardEl);
	}

	function onKeydown(event: KeyboardEvent): void {
		// A line has no answers, and no key for one.
		if (event.defaultPrevented || folded) return;
		const action = cardKey(arming, event);
		if (action === null) return;
		// Captured, so a repeat never reaches a focused button's own Enter.
		event.preventDefault();
		event.stopPropagation();
		if (action === 'approve') decide();
		// Esc inside the card is Deny — the layer to peel is the decision
		// itself, not the turn behind it, so it stops short of the shell's
		// global handler, which would cancel that turn.
		else if (action === 'deny') deny(approval, note);
	}
</script>

<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<article
	class="card"
	data-part="approval-card card"
	class:card--danger={dangerous}
	data-state={states({ danger: dangerous, folded })}
	tabindex="-1"
	bind:this={cardEl}
	data-approval-card={approval.toolCallId}
	aria-label={`Approval required${chat ? ` in ${chat}` : ''}: ${summary}`}
	onkeydowncapture={onKeydown}
	onfocusin={onFocusin}
	onfocusout={keys.focusout}
>
	<p class="announce" data-part="approval-announce" role="status">{#if announced}Approval needed{chat ? ` in ${chat}` : ''}: {summary}{/if}</p>
	{#if folded}
		<ProposalLine
			title={['Approval needed', count].filter(Boolean).join(' · ')}
			about={summary}
			icon="alert"
			signed
			spoken={dangerous ? 'dangerous' : undefined}
			onopen={() => unfold(APPROVALS, cardEl)}
		/>
	{:else}
		<header class="head" data-part="approval-head card-head">
			<span class="head-icon" data-part="approval-head-icon" aria-hidden="true"><Icon name="alert" size={16} /></span>
			<CardSign name="warn" />
			<div class="head-text" data-part="approval-head-text">
				{#if where}<span class="chat" data-part="approval-chat">{where}</span>{/if}
				<span class="title" data-part="approval-title card-title title" {@attach named === 'call' && title.watch}>{summary}</span>
				{#if workerLine(approval)}
					<span class="who" data-part="approval-who" title={approval.worker?.task ?? ''}>{workerLine(approval)}</span>
				{/if}
				<span class="meta" data-part="approval-meta">
					<code class="tool" data-part="approval-tool code">{approval.toolName}</code>
					<span class="badge badge--{approval.decisionClass}" data-part="approval-badge badge" data-state={approval.decisionClass}>
						Class {approval.decisionClass}{dangerous ? ' · dangerous' : ''}
					</span>
				</span>
			</div>
		</header>

		<div class="body" data-part="approval-body">
			{#if diff !== null}
				<p class="diff-head" data-part="approval-diff-head">{diffHeadline(diff)}</p>
				<pre class="code diff" data-part="approval-code code" aria-label="Proposed change" {@attach unseen.watch}>{#each diffLines(diff) as line}<span class="diff-line diff-line--{classifyDiffLine(line)}" data-part="approval-diff-line" data-state={classifyDiffLine(line)}>{reveal(line)}</span>{'\n'}{/each}</pre>
			{/if}
			{#if lead !== null}
				<div class="lead" data-part="approval-lead">
					<span class="key" data-part="approval-key">{lead.key}</span>
					<pre class="code" data-part="approval-code code" {@attach diff === null && unseen.watch}>{reveal(lead.value)}</pre>
				</div>
			{/if}
			{#if rest !== null}
				<details class="rest" data-part="approval-rest fold">
					<summary data-part="fold-summary">{lead === null && diff === null ? 'Arguments' : 'All arguments'}</summary>
					<pre class="code" data-part="approval-code code">{reveal(rest)}</pre>
				</details>
			{/if}
			{#if hidden}
				<p class="hidden-warn" data-part="approval-hidden-warn">
					This call contains hidden or reordering characters. They are shown as ⟨…⟩ markers.
				</p>
			{/if}
			{#if secret}
				<p class="hidden-warn" data-part="approval-hidden-warn">
					This {named} contains a key or password. It is shown as {REDACTED}.
				</p>
			{/if}
			<p class="reason" data-part="approval-reason">{approval.reason}</p>
			{#if approval.sandbox}
				<p
					class="sandbox"
					data-part="approval-sandbox"
					class:sandbox--weak={approval.sandbox.level !== 'full'}
					data-state={approval.sandbox.level !== 'full' ? 'weak' : undefined}
					title={(approval.sandbox.gaps ?? []).join('\n')}
				>
					{approval.sandbox.line}
				</p>
			{/if}
		</div>

		<footer class="actions" data-part="approval-actions card-actions actions">
			{#if unseen.long || title.long}
				<p class="more" class:more--seen={toScroll === 0} data-part="approval-more" data-state={toScroll === 0 ? 'seen' : undefined}>
					{toScroll} more {toScroll === 1 ? 'line' : 'lines'} to scroll to
				</p>
			{/if}
			{#if alwaysAllowable}
				<label class="remember" data-part="approval-remember check-label" title={ruleLabel}>
					<input
						data-part="checkbox"
						type="checkbox"
						checked={scope === 'call'}
						onchange={(e) => (scope = e.currentTarget.checked ? 'call' : null)}
						aria-label={approval.alwaysAllowText ?? `Always allow in this workspace: ${ruleLabel}`}
					/>
					<!-- TD-5281: never on a child's card; the daemon proposes no rule for one.
					     TD-5471: a signed-in site's offer is the daemon's own words. -->
					<span>{offer}</span>
				</label>
			{/if}
			{#if toolAllowable}
				<label class="remember" data-part="approval-remember approval-remember-tool check-label" title={`In this workspace: ${approval.toolName}(**) → auto`}>
					<input
						data-part="checkbox"
						type="checkbox"
						checked={scope === 'tool'}
						onchange={(e) => (scope = e.currentTarget.checked ? 'tool' : null)}
					/>
					<span>{ALLOW_TOOL_OFFER}</span>
				</label>
			{/if}
			<div class="decide" data-part="approval-decide">
				<input
					class="note"
					data-part="approval-note field"
					type="text"
					placeholder="Note for the model (optional)"
					bind:value={note}
					aria-label="Optional denial note"
				/>
				{#if waiting !== null}<p class="waiting" data-part="approval-waiting" role="status">{waiting}</p>{/if}
				<div class="buttons" data-part="approval-buttons actions">
					<button
						class="btn btn--deny"
						data-part="approval-deny button button-danger"
						class:btn--arming={!arming.armed}
						data-state={!arming.armed ? 'arming' : undefined}
						type="button"
						disabled={waiting !== null}
						aria-disabled={!arming.armed}
						onpointerdown={press}
						onclick={(e) => clicked(e, () => deny(approval, note))}
					>
						Deny {#if keys.named}<kbd data-part="kbd" aria-hidden="true">Esc</kbd>{/if}
					</button>
					<button
						class="btn btn--approve"
						data-part="approval-approve button button-primary"
						class:btn--arming={!arming.armed}
						data-state={!arming.armed ? 'arming' : undefined}
						type="button"
						disabled={waiting !== null}
						aria-disabled={!arming.armed}
						onpointerdown={press}
						onclick={(e) => clicked(e, decide)}
					>
						{remember ? 'Always allow' : 'Approve'} {#if keys.named}<kbd data-part="kbd" aria-hidden="true">{chord}</kbd>{/if}
					</button>
				</div>
			</div>
		</footer>
	{/if}
</article>

<style>
	.card {
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
		padding: var(--space-4);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		/* Class B (the default card) reads as a warning; class C turns the
		   leading edge danger-red so dangerous calls are distinct (AC #4). */
		border-left: var(--space-1) solid var(--color-warn);
		border-radius: var(--radius-lg);
		box-shadow: var(--shadow-md);
		animation: rise var(--dur-enter) var(--ease-out);
	}

	.chat {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	/* Spoken when the card appears; the card itself does not take focus. */
	.announce {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
		white-space: nowrap;
	}

	/* Inert for ARM_MS after it appears, and visibly so. */
	.btn--arming {
		opacity: 0.55;
		cursor: default;
	}

	/* Drawn for plain :focus too: the reveal from the tray still moves
	   focus here, and a keyboard user must see where it landed. */
	.card:focus {
		outline: var(--focus-ring);
		outline-offset: 2px;
	}

	.card--danger {
		border-left-color: var(--color-err);
	}

	.head {
		display: flex;
		align-items: flex-start;
		gap: var(--space-3);
	}

	.head-icon {
		display: inline-flex;
		margin-top: 2px;
		color: var(--color-warn);
		flex-shrink: 0;
	}

	.card--danger .head-icon {
		color: var(--color-err);
	}

	.head-text {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		min-width: 0;
	}

	.sandbox {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.sandbox--weak {
		color: var(--color-warn);
	}

	.who {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		overflow-wrap: anywhere;
	}

	.title {
		font-size: var(--text-base);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
		overflow-wrap: anywhere;
	}

	.meta {
		display: flex;
		align-items: center;
		flex-wrap: wrap;
		gap: var(--space-2);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.tool {
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.badge {
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		padding: 0 var(--space-2);
		border: var(--border-width) solid transparent;
		border-radius: var(--radius-pill);
		line-height: var(--leading-relaxed);
		flex-shrink: 0;
	}

	.badge--A { color: var(--color-accent); border-color: var(--color-accent); }
	.badge--B { color: var(--color-warn); border-color: var(--color-warn); }
	.badge--C { color: var(--color-err); border-color: var(--color-err); }

	.body {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.hidden-warn {
		margin: 0;
		color: var(--color-warn);
		font-size: var(--text-sm);
	}

	.lead {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
	}

	.key {
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		color: var(--color-ink-secondary);
	}

	.code {
		margin: 0;
		padding: var(--space-2) var(--space-3);
		background: var(--color-sunken);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		line-height: var(--leading-normal);
		white-space: pre-wrap;
		word-break: break-word;
		max-height: var(--space-16);
		overflow-y: auto;
	}

	/* The diff gets more room than an argument dump: it is the decision. */
	.diff-head {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.diff {
		/* Tall enough to read a change before approving it (APPROVE-03). */
		max-height: calc(var(--space-16) * 5);
	}

	/* A line too long for the box goes on under itself, set in: at the right of the
	   box nobody saw it, or that there was more of it. */
	.diff-line {
		display: inline-block;
		width: 100%;
		box-sizing: border-box;
		padding-left: 2ch;
		text-indent: -2ch;
	}
	.diff-line--add { color: var(--color-ok); }
	.diff-line--del { color: var(--color-err); }
	.diff-line--hunk { color: var(--color-accent); }
	.diff-line--meta { color: var(--color-ink-muted); font-weight: var(--weight-semibold); }
	.diff-line--context { color: var(--color-ink-secondary); }

	.rest summary {
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		cursor: pointer;
		margin-bottom: var(--space-1);
	}

	.rest summary:hover {
		color: var(--color-ink);
	}

	.reason {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	/* TD-5528: the bar the card sits in scrolls, and the buttons do not
	   scroll out of it. The offset covers the bar's own bottom padding. */
	.actions {
		position: sticky;
		bottom: calc(-1 * var(--space-3));
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		margin: 0 calc(-1 * var(--space-4)) calc(-1 * var(--space-4));
		padding: var(--space-2) var(--space-4) var(--space-4);
		background: var(--color-lifted);
		border-radius: 0 0 var(--radius-lg) var(--radius-lg);
	}

	/* Once the end was in view it keeps its place, so the answers keep theirs. */
	.more {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-warn);
	}

	.more--seen {
		visibility: hidden;
	}

	.remember {
		display: inline-flex;
		align-items: center;
		gap: var(--space-2);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		cursor: pointer;
		align-self: flex-start;
	}

	.remember input {
		accent-color: var(--color-accent);
		margin: 0;
	}

	.decide {
		display: flex;
		align-items: center;
		flex-wrap: wrap;
		gap: var(--space-3);
	}

	.note {
		flex: 1;
		min-width: min(12rem, 100%);
		font-size: var(--text-sm);
		padding: var(--space-2) var(--space-3);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-ground);
		color: var(--color-ink);
	}

	.note::placeholder {
		color: var(--color-ink-muted);
	}

	.buttons {
		display: flex;
		gap: var(--space-2);
		flex-shrink: 0;
		margin-left: auto;
	}

	.btn {
		display: inline-flex;
		align-items: center;
		gap: var(--space-2);
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		padding: var(--space-2) var(--space-4);
		border: var(--border-width) solid transparent;
		border-radius: var(--radius-md);
		cursor: pointer;
		transition:
			background var(--transition-fast),
			border-color var(--transition-fast),
			color var(--transition-fast);
	}

	.btn:disabled {
		cursor: not-allowed;
	}

	.waiting {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.btn kbd {
		font-family: var(--font-sans);
		font-size: 10px;
		line-height: 1;
		padding: 2px 4px;
		border: 1px solid currentColor;
		border-radius: var(--radius-sm);
		opacity: 0.6;
	}

	/* Approve is the one filled control on the card: the action you take
	   nine times in ten should be the one that looks like a button. */
	.btn--approve {
		background: var(--color-primary);
		color: var(--color-on-primary);
	}

	.btn--approve:hover {
		background: var(--color-primary-hover);
	}

	/* Deny stays quiet until pointed at; a red outline next to every
	   approval made the safe path look like the alarming one. */
	.btn--deny {
		background: transparent;
		color: var(--color-ink-secondary);
		border-color: var(--color-hairline);
	}

	.btn--deny:hover {
		color: var(--color-err);
		border-color: var(--color-err);
	}

	/* On a phone what is asked needs the height, the more so with large letters or
	   with the keyboard up: where the card does not fit, the answers alone stand
	   still, with the words about what is out of view over them. The tick box and
	   the note are scrolled to. */
	@media (max-width: 639px) and (min-device-height: 500px) {
		.card:first-child {
			/* One row of answers, until they were measured (unseen-lines). */
			--answers-height: 56px;
		}

		.card:first-child :is(.actions, .decide) {
			display: contents;
		}

		.card:first-child .buttons {
			position: sticky;
			z-index: 1;
			flex: none;
			bottom: var(--answers-foot, calc(-1 * var(--space-3)));
			flex-wrap: wrap;
			justify-content: flex-end;
			margin: calc(-1 * var(--space-3)) calc(-1 * var(--space-4)) calc(-1 * var(--space-4));
			padding: var(--space-2) var(--space-4) var(--space-4);
			background: var(--answers-ground, var(--color-lifted));
			border-radius: 0 0 var(--radius-lg) var(--radius-lg);
		}

		.card:first-child .more {
			position: sticky;
			z-index: 1;
			bottom: calc(var(--answers-foot, calc(-1 * var(--space-3))) + var(--answers-height));
			margin: 0 calc(-1 * var(--space-4));
			padding: 2px var(--space-4) 0;
			background: var(--answers-ground, var(--color-lifted));
		}

		.card:first-child .remember {
			margin-top: var(--space-2);
		}

		.card:first-child .note {
			flex: none;
			min-width: 0;
			margin-top: calc(-1 * var(--space-1));
		}

		/* Whoever comes to them by key sees them above the answers. In the other
		   looks the bar keeps that room (scroll-padding). */
		:global(:root[data-look='classic']) .card:first-child :is(.note, .remember input) {
			scroll-margin-bottom: calc(var(--answers-height) + var(--space-2));
		}
	}

	/* A phone on its side has the width for one row of them. The other looks have
	   a place of their own for the answers there. */
	@media (pointer: coarse) and (max-device-height: 499px) {
		:global(:root[data-look='classic']) .actions {
			flex-flow: row wrap;
			align-items: center;
			gap: var(--space-1) var(--space-3);
			padding-top: var(--space-1);
		}

		:global(:root[data-look='classic']) .more {
			flex: 1 0 100%;
		}

		:global(:root[data-look='classic']) .decide {
			flex: 1 1 22rem;
		}

		:global(:root[data-look='classic']) .remember {
			align-self: center;
		}
	}
</style>
