<script lang="ts">
	// Wake-up card (TD-4303): presentational view of autonomy_summary.
	// One control opens the ledger in the OS editor and copies the branch.
	import { localWorkspacePath } from "../session-status.svelte.js";
	import { wakeup } from "../wakeup.svelte.js";
	import { openBranchAndLedger, stoppedText } from "../wakeup";
	import { pending as steeringPending } from "../steering-proposal-store.svelte.js";
	import { runProposalsLine } from "../steering-proposal";
	import CardSign from './CardSign.svelte';

	let copied = $state(false);
	// TD-5140: a restart closes open proposals, so "waiting" needs a card.
	const openFromRun = $derived(steeringPending.filter((p) => p.autonomy && p.open).length);

	async function openBoth(): Promise<void> {
		if (wakeup.summary === null) return;
		// Another computer's ledger is on that computer: only the branch is
		// copied (TD-5015).
		const result = await openBranchAndLedger(wakeup.summary, localWorkspacePath());
		copied = result.copied;
	}
</script>

{#if wakeup.summary}
	<section class="wakeup" data-part="wakeup-card card card-box" aria-label="Autonomy summary">
		<CardSign name="note" />
		<header class="head" data-part="wakeup-head card-head">
			<h2 class="title" data-part="wakeup-title card-title title">Autonomy stopped</h2>
			<p class="reason" data-part="wakeup-reason">{stoppedText(wakeup.summary.reason)}</p>
		</header>
		<dl class="facts" data-part="wakeup-facts pairs">
			<div class="row" data-part="wakeup-row">
				<dt>Branch</dt>
				<dd><code>{wakeup.summary.branch || "(none)"}</code></dd>
			</div>
			<div class="row" data-part="wakeup-row">
				<dt>Ledger</dt>
				<dd><code>{wakeup.summary.ledger_path}</code></dd>
			</div>
			<div class="row" data-part="wakeup-row">
				<dt>Changed</dt>
				<dd>
					{#if wakeup.summary.changed.length === 0}
						(none)
					{:else}
						<ul>
							{#each wakeup.summary.changed as path (path)}
								<li><code>{path}</code></li>
							{/each}
						</ul>
					{/if}
				</dd>
			</div>
			{#if (wakeup.summary.waiting ?? []).length > 0}
				<div class="row" data-part="wakeup-row">
					<dt>Waits for you</dt>
					<dd>
						<ul>
							{#each wakeup.summary.waiting ?? [] as item, i (`${i}:${item}`)}
								<li>{item}</li>
							{/each}
						</ul>
					</dd>
				</div>
			{/if}
			{#if wakeup.summary.refusals.length > 0}
				<div class="row" data-part="wakeup-row">
					<dt>Only you can allow</dt>
					<dd>
						<ul>
							{#each wakeup.summary.refusals as item, i (`${i}:${item}`)}
								<li>{item}</li>
							{/each}
						</ul>
					</dd>
				</div>
			{/if}
			{#if (wakeup.summary.steering_proposals ?? []).length > 0}
				<div class="row" data-part="wakeup-row">
					<dt>Steering edits</dt>
					<dd>
						{runProposalsLine(openFromRun)}
						<ul>
							{#each wakeup.summary.steering_proposals ?? [] as item, i (`${i}:${item}`)}
								<li><code>{item}</code></li>
							{/each}
						</ul>
					</dd>
				</div>
			{/if}
			{#if wakeup.summary.ledger_excerpt}
				<div class="row excerpt" data-part="wakeup-row">
					<dt>Ledger excerpt</dt>
					<dd><pre>{wakeup.summary.ledger_excerpt}</pre></dd>
				</div>
			{/if}
		</dl>
		<button class="open" data-part="wakeup-open button" type="button" onclick={() => void openBoth()}>
			{copied ? "Opened ledger · branch copied" : "Open branch and ledger"}
		</button>
	</section>
{/if}

<style>
	.wakeup {
		margin: 0 var(--space-4) var(--space-3);
		padding: var(--space-4);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-lifted);
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
	}

	.head {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
	}

	.title {
		margin: 0;
		font-size: var(--text-sm);
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
	}

	.reason {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.facts {
		margin: 0;
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.row {
		display: grid;
		grid-template-columns: 7rem 1fr;
		gap: var(--space-2);
		font-size: var(--text-sm);
	}

	dt {
		margin: 0;
		color: var(--color-ink-muted);
	}

	dd {
		margin: 0;
		color: var(--color-ink);
		min-width: 0;
	}

	code {
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		word-break: break-all;
	}

	ul {
		margin: 0;
		padding-left: var(--space-4);
	}

	pre {
		margin: 0;
		white-space: pre-wrap;
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.open {
		align-self: flex-start;
		padding: var(--space-2) var(--space-3);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		cursor: pointer;
	}

	.open:hover {
		border-color: var(--color-ink-muted);
	}
</style>
