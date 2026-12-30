<script lang="ts">
	// The card of HeldAsksBar: one row for each thing that waits. A command or a
	// file is shown as it will run, as on the approval card, with its reason. The
	// commands of one line that ask are one row, each in a box of its own.
	// One press answers every row, so the card says how much of the list was not
	// in view yet, as the approval card does for a long command.
	import { onMount, untrack } from 'svelte';
	import { SvelteMap } from 'svelte/reactivity';
	import { callParts, diffHeadline, workerLine } from '../approval';
	import { classifyDiffLine, diffLines } from '../entry-view';
	import { answerLabels, cardTitle, goLabel, isHalf, isQuestion, newChoice, rowName, type Choice } from '../held-asks';
	import { canAnswerHeld, held, sendAnswers } from '../held-asks-store.svelte.js';
	import { approvalWaitCopy } from '../machines';
	import { machineNameFor } from '../machines.svelte.js';
	import { isFolded, takePlace, unfold } from '../proposal-fold.svelte.js';
	import type { HeldAsk } from '../protocol';
	import { ANSWER_TEXT_MAX, toggle } from '../question';
	import { REDACTED } from '../redact';
	import { hasHidden, reveal } from '../reveal';
	import { UnseenLines } from '../unseen-lines.svelte.js';
	import CardSign from './CardSign.svelte';
	import Icon from './Icon.svelte';
	import ProposalLine from './ProposalLine.svelte';
	import Markdown from './chat/Markdown.svelte';

	const asks = untrack(() => held.asks);
	const title = cardTitle(asks);
	const choices = new SvelteMap<string, Choice>(asks.map((ask) => [ask.id, newChoice(ask)]));

	let el: HTMLElement | undefined = $state();
	let touched = $state(false);
	untrack(() => takePlace({ kind: 'held', id: 'held', card: () => el, touched: () => touched }));
	const folded = $derived(isFolded('held'));

	const waiting = $derived(
		canAnswerHeld() ? null : approvalWaitCopy(machineNameFor(held.sessionId ?? '') ?? ''),
	);
	const locked = $derived(held.sent || waiting !== null);
	const half = $derived(asks.some((ask) => isHalf(choices.get(ask.id)!)));

	const unseen = new UnseenLines();

	// The live region is on the page before its text, so it is read.
	let announced = $state(false);
	onMount(() => {
		announced = true;
	});

	function set(ask: HeldAsk, change: Partial<Choice>): void {
		touched = true;
		choices.set(ask.id, { ...choices.get(ask.id)!, ...change });
	}

	function setDraft(ask: HeldAsk, at: number, change: (draft: Choice['drafts'][number]) => Choice['drafts'][number]): void {
		set(ask, { drafts: choices.get(ask.id)!.drafts.map((draft, i) => (i === at ? change(draft) : draft)) });
	}
</script>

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
		{@const draft = choices.get(ask.id)!.drafts[at]}
		<fieldset class="question" data-part="question" data-state={question.multi_select ? 'several' : undefined} disabled={locked}>
			<legend class="name" data-part="question-ask">
				<span data-part="question-text">{question.question}</span>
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
{/snippet}

<article
	class="card"
	data-part="asks-card question-card card card-box"
	data-state={folded ? 'folded' : undefined}
	tabindex="-1"
	aria-label={title}
	bind:this={el}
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
				{@const allow = choices.get(ask.id)!.allow}
				<li class="row" data-part="asks-row" data-kind={ask.kind}>
					{#if isQuestion(ask)}
						{@render questions(ask)}
					{:else}
						<div class="top">
							<span class="name" data-part="approval-title">
								{reveal(rowName(ask))}{#if ask.decision_class === 'C' && ask.kind === 'call'}<span class="danger" data-part="asks-danger">{' · dangerous'}</span>{/if}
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
										onclick={() => set(ask, { allow: yes })}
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
			{#if held.notice !== null}<p class="notice" data-part="question-notice notice" role="alert">{held.notice}</p>{/if}
			{#if waiting !== null}<p class="hint" data-part="question-waiting" role="status">{waiting}</p>{/if}
			{#if held.sent}<p class="hint" data-part="question-waiting" role="status">Sending your answer…</p>{/if}
			<div class="buttons" data-part="question-buttons actions">
				<button class="go" data-part="question-send button button-primary" type="button" disabled={locked || half} onclick={() => sendAnswers(choices)}>
					{goLabel(asks, choices)}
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
