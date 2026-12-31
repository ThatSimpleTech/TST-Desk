<script lang="ts">
	// Code rail surface (TD-5440).
	//
	// Project cards and their recent milestones, from the feed folder your
	// own tools write. Read-only: nothing here sends anything but
	// get_code_feed. Live: the daemon pushes a change within seconds, and a
	// paired computer's copy within its refresh. Cards that need you come
	// first. Times show in this device's own time zone.
	import EmptyState from './EmptyState.svelte';
	import {
		EVENTS_SHOWN,
		KIND_WORDS,
		STATE_WORDS,
		emptyCopy,
		eventsFor,
		feedGroups,
		needsYou,
		orderedCards,
		orphanEvents,
		stampWords,
		stateTone,
		updatedWords,
	} from '../code-feed';
	import { codeFeed } from '../code-feed.svelte.js';
	import { machines } from '../machines.svelte.js';
	import { STATUS_WORDS } from '../machines';
	import type { CodeFeedEntry } from '../protocol';

	// Relative times ("4 minutes ago") move on their own between pushes.
	let now = $state(Date.now());
	$effect(() => {
		const timer = setInterval(() => (now = Date.now()), 30_000);
		return () => clearInterval(timer);
	});

	let groups = $derived(feedGroups(codeFeed.feeds, machines.list, machines.loaded));
	let empty = $derived(emptyCopy(groups, codeFeed.outdated));
	// Name the computer whenever a feed is another's, even when it is the only
	// one so far, so its cards never read as this computer's.
	let showHeadings = $derived(groups.some((g) => g.name !== null));

	// Per-card "Show all" and per-line expansion, keyed so a push keeps them.
	let showAll = $state<Record<string, boolean>>({});
	let expanded = $state<Record<string, boolean>>({});

	function lineKey(group: string, event: CodeFeedEntry, index: number): string {
		return `${group}|${event.card}|${event.ts}|${index}`;
	}

	function machineStatus(key: string): string | null {
		const machine = machines.list.find((m) => m.id === key);
		return machine === undefined || machine.status === 'connected'
			? null
			: STATUS_WORDS[machine.status];
	}
</script>

{#snippet eventList(group: string, events: CodeFeedEntry[], limit: number | null)}
	<ul class="events" data-part="code-page-events list">
		{#each limit === null ? events : events.slice(0, limit) as event, index (lineKey(group, event, index))}
			{@const key = lineKey(group, event, index)}
			<li class="event" data-part="code-page-event row">
				<span class="event-time" data-part="code-page-event-time">{stampWords(event.ts, now) ?? ''}</span>
				<span class="chip chip-kind" data-part="code-page-chip chip" data-kind={event.kind ?? 'note'}
					>{KIND_WORDS[event.kind ?? 'note']}</span
				>
				<button
					type="button"
					class="event-text"
					data-part="code-page-event-text row-button"
					class:event-open={expanded[key]}
					data-state={expanded[key] ? 'open' : undefined}
					aria-expanded={expanded[key] === true}
					onclick={() => (expanded = { ...expanded, [key]: !expanded[key] })}
				>
					{#if event.source}<span class="event-source" data-part="code-page-event-source">{event.source}</span>{/if}
					{event.text}
				</button>
			</li>
		{/each}
	</ul>
{/snippet}

<div class="pane" data-part="code-page">
	<section class="col" data-part="code-page-column" aria-label="Code">
		<h1 class="title" data-part="code-page-title title">Code</h1>
		<p class="lede" data-part="code-page-lede hint">Where each project stands, updated live by the tools that run it.</p>

		{#if empty !== null}
			<EmptyState align="start" title={empty.title} body={empty.body} />
		{/if}

		{#each groups as group (group.key)}
			{@const feed = group.feed}
			<div class="group" data-part="code-page-group">
				{#if showHeadings}
					<h2 class="group-name" data-part="code-page-group-name title">
						{group.name ?? 'This computer'}
						{#if group.name !== null && machineStatus(group.key) !== null}
							<span class="group-status" data-part="code-page-group-status">{machineStatus(group.key)}</span>
						{/if}
					</h2>
				{/if}
				{#if feed.unsupported}
					<p class="notice" data-part="code-page-notice notice" role="status">
						{group.name ?? 'This computer'} has an older TST Desk without Code. Update it to see
						its projects here.
					</p>
				{/if}

				<ul class="cards" data-part="code-page-cards list">
					{#each orderedCards(feed.cards ?? []) as card (card.id)}
						{@const events = eventsFor(feed, card.id)}
						{@const allKey = `${group.key}|${card.id}`}
						<li class="card" data-part="code-page-card card" class:card-needs={needsYou(card)} data-state={needsYou(card) ? 'needs-you' : undefined}>
							<div class="card-head" data-part="code-page-card-head">
								<h3 class="card-title" data-part="code-page-card-title title">{card.title}</h3>
								{#if card.state}
									<span class="chip" data-part="code-page-chip chip" data-tone={stateTone(card.state)} data-state={stateTone(card.state)}>{STATE_WORDS[card.state]}</span>
								{/if}
							</div>
							<p class="meta" data-part="code-page-meta">
								{#if card.owner}<span>Run by {card.owner}</span>{/if}
								{#if updatedWords(card, now) !== null}<span>{updatedWords(card, now)}</span>{/if}
							</p>
							{#if needsYou(card)}
								<div class="needs" data-part="code-page-needs" role="note">
									<span class="label" data-part="code-page-label">Needs you</span>
									<p class="value" data-part="code-page-value">{card.needs_you}</p>
								</div>
							{/if}
							<dl class="fields" data-part="code-page-fields pairs">
								{#if card.where}<dt>Where it stands</dt><dd>{card.where}</dd>{/if}
								{#if card.now}<dt>Running now</dt><dd>{card.now}</dd>{/if}
								{#if card.next}<dt>Next</dt><dd>{card.next}</dd>{/if}
							</dl>
							{#if events.length > 0}
								{@render eventList(group.key, events, showAll[allKey] ? null : EVENTS_SHOWN)}
								{#if events.length > EVENTS_SHOWN}
									<button
										type="button"
										class="more"
										data-part="code-page-more link-button"
										onclick={() => (showAll = { ...showAll, [allKey]: !showAll[allKey] })}
									>
										{showAll[allKey] ? 'Show fewer' : `Show all ${events.length}`}
									</button>
								{/if}
							{/if}
						</li>
					{/each}
				</ul>

				{#if orphanEvents(feed).length > 0}
					<div class="card" data-part="code-page-card card">
						<h3 class="card-title" data-part="code-page-card-title title">Other</h3>
						{@render eventList(group.key, orphanEvents(feed), null)}
					</div>
				{/if}

				{#if (feed.problems ?? []).length > 0}
					<div class="problems" data-part="code-page-problems" role="status">
						<span class="label" data-part="code-page-label">Couldn't read</span>
						<ul>
							<!-- One file can have several problems (bad, long and cut lines). -->
							{#each feed.problems ?? [] as problem, index (index)}
								<li>
									{#if problem.file}<code>{problem.file}</code>{': '}{/if}{problem.reason}
								</li>
							{/each}
						</ul>
					</div>
				{/if}
			</div>
		{/each}
	</section>
</div>

<style>
	.pane {
		height: 100%;
		min-height: 0;
		overflow: auto;
		background: var(--color-ground);
	}

	.col {
		max-width: 52rem;
		padding: var(--space-8) var(--space-6);
	}

	.title {
		margin: 0;
		font-family: var(--font-display);
		font-size: var(--text-3xl);
		font-weight: var(--weight-title);
		letter-spacing: var(--tracking-display);
		line-height: var(--leading-tight);
		color: var(--color-ink);
	}

	.lede {
		margin: var(--space-3) 0 var(--space-6);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.group + .group {
		margin-top: var(--space-8);
	}

	.group-name {
		display: flex;
		align-items: baseline;
		gap: var(--space-2);
		margin: 0 0 var(--space-3);
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink-secondary);
	}

	.group-status {
		font-size: var(--text-xs);
		font-weight: var(--weight-normal);
		color: var(--color-ink-muted);
	}

	.cards {
		list-style: none;
		margin: 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
	}

	.card {
		border: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
		border-radius: var(--radius-md);
		padding: var(--space-4);
		color: var(--color-ink);
	}

	.card + .problems,
	.cards + .card {
		margin-top: var(--space-3);
	}

	.card-needs {
		border-color: var(--color-warn);
		box-shadow: inset 3px 0 0 var(--color-warn);
	}

	.card-head {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		flex-wrap: wrap;
	}

	.card-title {
		margin: 0;
		font-size: var(--text-base);
		font-weight: var(--weight-medium);
	}

	.meta {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-1) var(--space-3);
		margin: var(--space-1) 0 0;
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	.chip {
		font-size: var(--text-xs);
		line-height: var(--leading-relaxed);
		padding: 0 var(--space-2);
		border-radius: var(--radius-pill);
		border: var(--border-width) solid var(--color-hairline);
		color: var(--color-ink-secondary);
		white-space: nowrap;
	}

	.chip[data-tone='ok'] {
		color: var(--color-ok);
		border-color: var(--color-ok);
	}

	.chip[data-tone='warn'],
	.chip[data-kind='needs_you'] {
		color: var(--color-warn);
		border-color: var(--color-warn);
	}

	.chip[data-tone='err'] {
		color: var(--color-err);
		border-color: var(--color-err);
	}

	.chip[data-tone='info'],
	.chip[data-kind='report'] {
		color: var(--color-accent);
		border-color: var(--color-accent);
	}

	.needs {
		margin-top: var(--space-3);
		padding: var(--space-2) var(--space-3);
		border-radius: var(--radius-sm);
		background: var(--color-sunken);
	}

	.label {
		display: block;
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-warn);
	}

	.value {
		margin: var(--space-1) 0 0;
		font-size: var(--text-sm);
		white-space: pre-wrap;
	}

	.fields {
		display: grid;
		grid-template-columns: max-content 1fr;
		gap: var(--space-1) var(--space-3);
		margin: var(--space-3) 0 0;
		font-size: var(--text-sm);
	}

	.fields dt {
		color: var(--color-ink-muted);
	}

	.fields dd {
		margin: 0;
		white-space: pre-wrap;
		min-width: 0;
		overflow-wrap: anywhere;
	}

	.events {
		list-style: none;
		margin: var(--space-3) 0 0;
		padding: var(--space-3) 0 0;
		border-top: var(--border-width) solid var(--color-hairline);
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.event {
		display: grid;
		grid-template-columns: max-content max-content 1fr;
		align-items: baseline;
		gap: var(--space-2);
		font-size: var(--text-sm);
	}

	.chip-kind {
		justify-self: start;
	}

	.event-time {
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		white-space: nowrap;
	}

	.event-text {
		min-width: 0;
		text-align: left;
		border: none;
		background: transparent;
		padding: 0;
		color: var(--color-ink);
		font: inherit;
		cursor: pointer;
		overflow-wrap: anywhere;
		display: -webkit-box;
		-webkit-line-clamp: 3;
		line-clamp: 3;
		-webkit-box-orient: vertical;
		overflow: hidden;
	}

	.event-source {
		margin-right: var(--space-1);
		color: var(--color-ink-muted);
	}

	.event-open {
		display: block;
		overflow: visible;
	}

	.more {
		margin-top: var(--space-2);
		border: none;
		background: transparent;
		padding: 0;
		font-size: var(--text-xs);
		color: var(--color-link);
		cursor: pointer;
	}

	.notice {
		margin: 0 0 var(--space-3);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.problems {
		margin-top: var(--space-3);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.problems ul {
		margin: var(--space-1) 0 0;
		padding-left: var(--space-4);
	}

	/* A phone: the time goes above its line so the text keeps the width. */
	@media (max-width: 639px), (pointer: coarse) and (max-device-height: 499px) {
		.col {
			padding: var(--space-6) var(--space-4);
		}

		.event {
			grid-template-columns: max-content 1fr;
		}

		.event-text {
			grid-column: 1 / -1;
		}

		.fields {
			grid-template-columns: 1fr;
		}

		.fields dd + dt {
			margin-top: var(--space-1);
		}
	}
</style>
