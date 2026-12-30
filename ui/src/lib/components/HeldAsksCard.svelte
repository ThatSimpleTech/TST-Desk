<script lang="ts">
	// The card of HeldAsksBar: one row for each thing that waits. A command or a
	// file is shown as it will run, as on the approval card, with its reason. The
	// commands of one line that ask are one row, each in a box of its own.
	// One press answers every row that was in view, so the card says how much of
	// the list was not, as the approval card does for a long command. The list can
	// change while the card stands open: it says so, what is new has no answer yet,
	// and a press that was meant for the list before does nothing (TD-5611).
	import { onMount, untrack } from 'svelte';
	import { callParts, diffHeadline, workerLine } from '../approval';
	import { classifyDiffLine, diffLines } from '../entry-view';
	import {
		answerLabels,
		answerMessage,
		canGo,
		cardTitle,
		changeLine,
		goLabel,
		isOpen,
		isQuestion,
		isTouched,
		marked,
		newChoice,
		openLine,
		rowName,
		type Choice,
	} from '../held-asks';
	import {
		canAnswerHeld,
		held,
		heldChoices,
		heldPress,
		listShown,
		sendAnswers,
		setChoice,
		takeFromOtherWindow,
	} from '../held-asks-store.svelte.js';
	import { approvalWaitCopy } from '../machines';
	import { machineNameFor } from '../machines.svelte.js';
	import { isFolded, takePlace, unfold } from '../proposal-fold.svelte.js';
	import type { HeldAsk } from '../protocol';
	import { ANSWER_TEXT_MAX, toggle } from '../question';
	import { REDACTED } from '../redact';
	import { hasHidden, reveal } from '../reveal';
	import { onceInView, UnseenLines, type CameBy } from '../unseen-lines.svelte.js';
	import CardSign from './CardSign.svelte';
	import Icon from './Icon.svelte';
	import ProposalLine from './ProposalLine.svelte';
	import Markdown from './chat/Markdown.svelte';

	const asks = $derived(held.asks);
	const title = $derived(cardTitle(asks));
	const choiceOf = (ask: HeldAsk): Choice => heldChoices.get(ask.id) ?? newChoice(ask, true);

	let el: HTMLElement | undefined = $state();
	untrack(() =>
		takePlace({ kind: 'held', id: 'held', card: () => el, touched: () => asks.some((ask) => isTouched(choiceOf(ask))) }),
	);
	const folded = $derived(isFolded('held'));

	// What the last change of the list was, until the person does something here.
	let changed = $state('');
	/** The list as it stands open: what the next one is compared with. */
	let onScreen: ReadonlySet<string> | null = null;
	$effect.pre(() => {
		const ids = new Set(asks.map((ask) => ask.id));
		if (folded) {
			onScreen = null;
			return;
		}
		untrack(() => {
			if (onScreen !== null) heldPress.changed();
			const { came, gone } = listShown(onScreen);
			onScreen = ids;
			if (came + gone > 0) changed = changeLine(came, gone);
		});
	});

	function onStorage(event: StorageEvent): void {
		if (!takeFromOtherWindow(event)) return;
		heldPress.changed();
		changed = 'Your answers were changed in another window.';
	}

	const waiting = $derived(
		canAnswerHeld() ? null : approvalWaitCopy(machineNameFor(held.sessionId ?? '') ?? ''),
	);
	const locked = $derived(held.sent || waiting !== null);
	const ready = $derived(canGo(asks, heldChoices));
	/** Two answers can have the same words on the button (fresh-press.ts). */
	const sends = $derived(JSON.stringify(answerMessage('', asks, heldChoices)));

	// What the list says about itself, over the button. Once there was something to
	// say its line keeps its place: the rows would move under the finger.
	const news = $derived([changed, openLine(asks, heldChoices)].filter(Boolean).join(' '));
	let hadNews = $state(false);
	$effect.pre(() => {
		if (news !== '') hadNews = true;
	});

	const unseen = new UnseenLines();

	// The live region is on the page before its text, so it is read.
	let announced = $state(false);
	onMount(() => {
		announced = true;
	});

	function set(ask: HeldAsk, change: Partial<Choice>): void {
		changed = '';
		setChoice(ask, change);
	}

	function setDraft(ask: HeldAsk, at: number, change: (draft: Choice['drafts'][number]) => Choice['drafts'][number]): void {
		set(ask, { drafts: choiceOf(ask).drafts.map((draft, i) => (i === at ? change(draft) : draft)), said: false });
	}

	function inView(ask: HeldAsk, by: CameBy): void {
		if (choiceOf(ask).seen) return;
		setChoice(ask, { seen: true });
		// Without the person's doing the button takes one more along from now on.
		if (by === 'room' && !isOpen(choiceOf(ask))) heldPress.changed();
	}

	function go(): void {
		changed = '';
		sendAnswers();
	}
</script>

<svelte:window onstorage={onStorage} />

{#snippet fresh(ask: HeldAsk)}
	{#if choiceOf(ask).later}<span class="new" data-part="asks-new">{' · new'}</span>{/if}
{/snippet}

{#snippet call(ask: HeldAsk)}
	{@const parts = callParts(ask)}
	{@const raw = JSON.stringify(ask.arguments ?? null) + ask.summary + (ask.diff ?? '')}
	{#if parts.diff !== null}
		<p class="hint" data-part="approval-diff-head hint">{diffHeadline(parts.diff)}</p>
		<pre class="code" data-part="approval-code code" aria-label="Proposed change">{#each diffLines(parts.diff) as line}<span class="diff-line diff-line--{classifyDiffLine(line)}" data-part="approval-diff-line" data-state={classifyDiffLine(line)}>{reveal(line)}</span>{'\n'}{/each}</pre>
	{/if}
	{#each ask.parts?.length ? ask.parts : parts.lead === null ? [] : [parts.lead.value] as command}
		<pre class="code" data-part="approval-code code">{reveal(command)}</pre>
	{/each}
	{#if parts.rest !== null}
		<details class="rest" data-part="approval-rest fold">
			<summary data-part="fold-summary">{parts.lead === null && parts.diff === null ? 'Arguments' : 'All arguments'}</summary>
			<pre class="code" data-part="approval-code code">{reveal(parts.rest)}</pre>
		</details>
	{/if}
	{#if hasHidden(raw)}
		<p class="warn" data-part="approval-hidden-warn">This call contains hidden or reordering characters. They are shown as ⟨…⟩ markers.</p>
	{/if}
	{#if raw.includes(REDACTED)}
		<p class="warn" data-part="approval-hidden-warn">This call contains a key or password. It is shown as {REDACTED}.</p>
	{/if}
	{#if workerLine(ask)}<p class="hint" data-part="approval-who hint" title={ask.worker?.task ?? ''}>{workerLine(ask)}</p>{/if}
	{#if ask.reason}<p class="hint" data-part="approval-reason hint">{ask.reason}</p>{/if}
	{#if ask.ahead}<p class="hint" data-part="hint">Runs later, when the steps before it are done.</p>{/if}
	{#if ask.sandbox}
		<p
			class={ask.sandbox.level === 'full' ? 'hint' : 'warn'}
			data-part="approval-sandbox"
			data-state={ask.sandbox.level === 'full' ? undefined : 'weak'}
			title={(ask.sandbox.gaps ?? []).join('\n')}
		>
			{ask.sandbox.line}
		</p>
	{/if}
{/snippet}

{#snippet questions(ask: HeldAsk)}
	{#each ask.questions as question, at (at)}
		{@const draft = choiceOf(ask).drafts[at]}
		<fieldset class="question" data-part="question" data-state={question.multi_select ? 'several' : undefined} disabled={locked}>
			<legend class="name" data-part="question-ask" {@attach at === ask.questions.length - 1 && onceInView((by) => inView(ask, by))}>
				<span data-part="question-text">{question.question}</span>{@render fresh(ask)}
				{#if question.multi_select}<span class="hint" data-part="question-hint hint">Pick any that apply</span>{/if}
			</legend>
			<div class="options" data-part="question-options">
				{#each question.options as option (option.label)}
					{@const chosen = draft.selected.includes(option.label)}
					<button
						type="button"
						class="option"
						data-part="question-option option"
						data-state={chosen ? 'active' : undefined}
						aria-pressed={chosen}
						onclick={() => setDraft(ask, at, (before) => toggle(question, before, option.label))}
					>
						<span class="label" data-part="question-label">{option.label}</span>
						{#if option.description}<span class="hint" data-part="question-detail">{option.description}</span>{/if}
					</button>
				{/each}
			</div>
			<input
				class="own"
				data-part="question-own field"
				type="text"
				placeholder="Or type your own answer"
				maxlength={ANSWER_TEXT_MAX}
				aria-label={`Your own answer to: ${question.question}`}
				value={draft.text}
				oninput={(event) => {
					const text = event.currentTarget.value;
					setDraft(ask, at, (before) => ({ ...before, text }));
				}}
			/>
		</fieldset>
	{/each}
	{#if choiceOf(ask).later}
		{@const left = choiceOf(ask).said}
		<button
			type="button"
			class="pick leave"
			data-part="asks-pick asks-leave choice"
			data-state={left ? 'active' : undefined}
			aria-pressed={left}
			disabled={locked}
			onclick={() => set(ask, { said: !left, drafts: newChoice(ask).drafts })}>Leave it to the agent</button
		>
	{/if}
{/snippet}

<article
	class="card"
	data-part="asks-card question-card card card-box"
	data-state={folded ? 'folded' : undefined}
	tabindex="-1"
	aria-label={title}
	bind:this={el}
	{@attach heldPress.watch}
>
	<p class="announce" data-part="question-announce" role="status">{#if announced}{title}{/if}</p>
	{#if folded}
		<ProposalLine {title} about={reveal(asks[0].summary)} icon="message-square" onopen={() => unfold('held', el)} />
	{:else}
		<header class="head" data-part="question-head card-head">
			<CardSign name="ask" />
			<span class="head-icon" data-part="question-head-icon" aria-hidden="true"><Icon name="message-square" size={16} /></span>
			<span class="title" data-part="question-title card-title title">{title}</span>
		</header>

		<ul class="list" data-part="asks-list" {@attach unseen.watch}>
			{#each asks as ask (ask.id)}
				{@const allow = marked(choiceOf(ask))}
				<li class="row" data-part="asks-row" data-kind={ask.kind}>
					{#if isQuestion(ask)}
						{@render questions(ask)}
					{:else}
						<div class="top" {@attach onceInView((by) => inView(ask, by))}>
							<span class="name" data-part="approval-title">
								{reveal(rowName(ask))}{#if ask.decision_class === 'C' && ask.kind === 'call'}<span class="danger" data-part="asks-danger">{' · dangerous'}</span>{/if}{@render fresh(ask)}
							</span>
							<span class="answer" data-part="asks-answer choices" role="group" aria-label={`Your answer to: ${rowName(ask)}`}>
								{#each answerLabels(ask) as { yes, label } (label)}
									<button
										type="button"
										class="pick"
										data-part="asks-pick choice"
										data-state={allow === yes ? 'active' : undefined}
										aria-pressed={allow === yes}
										disabled={locked}
										onclick={() => set(ask, { allow: yes, said: true })}
									>
										{label}
									</button>
								{/each}
							</span>
						</div>
						{#if ask.kind === 'plan'}
							<div class="plan" data-part="plan-review-plan"><Markdown text={ask.plan} /></div>
						{:else}
							{@render call(ask)}
						{/if}
					{/if}
				</li>
			{/each}
		</ul>

		<footer class="actions" data-part="question-actions card-actions actions">
			{#if unseen.long}
				<p class="more" class:more--seen={unseen.count === 0} data-part="approval-more" data-state={unseen.count === 0 ? 'seen' : undefined}>
					{unseen.count} more {unseen.count === 1 ? 'line' : 'lines'} to scroll to
				</p>
			{/if}
			{#if hadNews}<p class="hint" class:more--seen={news === ''} data-part="asks-news hint" role="status">{news}</p>{/if}
			{#if held.notice !== null}<p class="notice" data-part="question-notice notice" role="alert">{held.notice}</p>{/if}
			{#if waiting !== null}<p class="hint" data-part="question-waiting" role="status">{waiting}</p>{/if}
			{#if held.sent}<p class="hint" data-part="question-waiting" role="status">Sending your answer…</p>{/if}
			<div class="buttons" data-part="question-buttons actions">
				<button class="go" data-part="question-send button button-primary" type="button" value={sends} disabled={locked || !ready} onclick={go}>
					{goLabel(asks, heldChoices)}
				</button>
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
		border-left: var(--space-1) solid var(--color-ask);
		border-radius: var(--radius-lg);
		box-shadow: var(--shadow-md);
		animation: rise var(--dur-enter) var(--ease-out);
	}

	.card:focus {
		outline: var(--focus-ring);
		outline-offset: 2px;
	}

	.announce {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
		white-space: nowrap;
	}

	.head {
		display: flex;
		align-items: center;
		gap: var(--space-2);
	}

	.head-icon {
		display: inline-flex;
		color: var(--color-ask-ink);
		flex-shrink: 0;
	}

	.title {
		font-size: var(--text-base);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
	}

	.list {
		display: flex;
		flex-direction: column;
		margin: 0;
		padding: 0;
		list-style: none;
	}

	.row {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		padding: var(--space-3) 0;
		border-top: var(--border-width) solid var(--color-hairline);
	}

	.top {
		display: flex;
		align-items: flex-start;
		justify-content: space-between;
		gap: var(--space-3);
	}

	.name {
		min-width: 0;
		font-size: var(--text-sm);
		color: var(--color-ink);
		overflow-wrap: anywhere;
	}

	.danger,
	.notice {
		color: var(--color-err);
	}

	.new {
		color: var(--color-ask-ink);
	}

	.leave {
		align-self: flex-start;
	}

	.answer {
		display: inline-flex;
		flex-shrink: 0;
		gap: var(--space-1);
	}

	.pick,
	.option,
	.go {
		min-height: 2.25rem;
		padding: var(--space-1) var(--space-3);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		cursor: pointer;
	}

	/* Weaker than a look's own mark for the chosen one. */
	.pick:where([aria-pressed='true']),
	.option[aria-pressed='true'] {
		color: var(--color-ink);
		background: var(--color-sunken);
		border-color: var(--color-ink-muted);
	}

	.go {
		color: var(--color-on-accent);
		background: var(--color-accent);
		border-color: var(--color-accent);
	}

	.pick:disabled,
	.option:disabled,
	.go:disabled {
		opacity: 0.55;
		cursor: not-allowed;
	}

	.pick:focus-visible,
	.option:focus-visible,
	.go:focus-visible,
	.own:focus-visible {
		outline: var(--focus-ring);
		outline-offset: 1px;
	}

	.code {
		margin: 0;
		padding: var(--space-2) var(--space-3);
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		color: var(--color-ink);
		white-space: pre-wrap;
		overflow-wrap: anywhere;
		background: var(--color-sunken);
		border-radius: var(--radius-sm);
	}

	.diff-line--add {
		color: var(--color-ok);
	}

	.diff-line--del {
		color: var(--color-err);
	}

	.hint,
	.rest,
	.warn,
	.more,
	.notice {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.warn,
	.more {
		color: var(--color-warn);
	}

	.more--seen {
		visibility: hidden;
	}

	.notice {
		color: var(--color-err);
	}

	.question {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		margin: 0;
		padding: 0;
		border: 0;
	}

	.question .name {
		padding: 0 0 var(--space-2);
	}

	.options {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
	}

	.option {
		display: flex;
		flex-direction: column;
		text-align: left;
	}

	.own {
		padding: var(--space-2) var(--space-3);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-ground);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
	}

	.plan {
		font-size: var(--text-sm);
		color: var(--color-ink);
		overflow-wrap: anywhere;
	}

	.actions {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.buttons {
		display: flex;
		justify-content: flex-end;
	}

	@media (pointer: coarse), (max-width: 639px) {
		.top {
			flex-direction: column;
		}

		.pick,
		.option,
		.own,
		.go {
			min-height: 44px;
		}

		.go {
			width: 100%;
		}
	}
</style>
