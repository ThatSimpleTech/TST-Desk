<script lang="ts">
	import EmptyState from './EmptyState.svelte';
	import KeptRules from './KeptRules.svelte';
	import TaskListView from './TaskListView.svelte';
	import { chat } from '../chat-store.svelte.js';
	import { approveGrokPlan, grok } from '../grok.svelte.js';
	import { staysOnCopy } from '../machines';
	import { machineNameFor } from '../machines.svelte.js';
	import { session } from '../session-status.svelte.js';
	import { progressLabel } from '../task-list';
	import { keptRulesFor, pinnedPlanFor, taskListFor, workGoalFor } from '../task-list-store.svelte.js';
	import { jobStateLabel, shellJobsFor } from '../shell-jobs-store.svelte.js';
	import Markdown from './chat/Markdown.svelte';
	import WorkersList from './WorkersList.svelte';
	import { workersFor } from '../workers-store.svelte.js';
	import { comparedWith } from '../todo-loop';
	import { lastEnding, leftGroups } from '../turn-ending';
	import { chatStatus } from '../work-status.svelte.js';

	let comment = $state('');

	function approve(): void {
		if (session.sessionId === null) return;
		if (approveGrokPlan(session.sessionId, comment)) comment = '';
	}

	let hasPlan = $derived(grok.planMarkdown.length > 0 || grok.planEntries.length > 0);
	// TD-5015: Grok's plan for another computer's session stays there; the
	// plan held here is this computer's last one.
	let remoteName = $derived(machineNameFor(session.sessionId));
	// TD-5122: the native loop's task list. Display only, so another
	// computer's session shows its list too: the hub forwards the events.
	let tasks = $derived(taskListFor(session.sessionId));
	// TD-5466: the goal the agent wrote heads its list.
	let goal = $derived(workGoalFor(session.sessionId));
	// TD-5597: what the person said once and holds for the whole chat.
	let kept = $derived(keptRulesFor(session.sessionId));
	let hasRules = $derived(kept.rules.length > 0 || kept.takenBack.length > 0);
	// TD-5123: the plan the person approved to end plan mode, pinned.
	let pinned = $derived(pinnedPlanFor(session.sessionId));
	// TD-5137: the session's background shell jobs. The daemon owns them;
	// this only lists what its newest `shell_jobs` event says.
	let jobs = $derived(shellJobsFor(session.sessionId));
	let runningJobs = $derived(jobs.filter((job) => job.status === 'running').length);
	// TD-5299: background delegate workers.
	let workerCount = $derived(workersFor(session.sessionId).length);
	// TD-5607: what the card at the end of the chat leaves out. A turn that runs
	// is changing it, so it is shown at rest.
	let messages = $derived(
		chat.sessionId === session.sessionId && chatStatus()?.live !== true ? chat.messages : [],
	);
	let ending = $derived(lastEnding(messages));
	let left = $derived(ending === null ? [] : leftGroups(ending, tasks));
	let compared = $derived(comparedWith(messages));
</script>

<div class="plan" data-part="plan-pane">
	{#if session.sessionId !== null}
		<WorkersList sessionId={session.sessionId} />
	{/if}
	{#if jobs.length > 0}
		<section class="native" data-part="plan-native" aria-label="Background jobs">
			<p class="progress" data-part="plan-progress">Background jobs · {runningJobs} running</p>
			<ul class="jobs" data-part="plan-jobs list">
				{#each jobs as job (job.job_id)}
					<li class="job" data-part="plan-job row">
						<span class="status" data-part="plan-status">{jobStateLabel(job)}</span>
						<code class="command" data-part="plan-command code" title={job.command}>{job.command}</code>
						<span class="id" data-part="plan-id">{job.job_id}</span>
					</li>
				{/each}
			</ul>
		</section>
	{/if}
	{#if session.sessionId !== null && hasRules}
		{#key session.sessionId}
			<KeptRules sessionId={session.sessionId} {kept} />
		{/key}
	{/if}
	{#if pinned !== '' || tasks.length > 0 || left.length > 0}
		{#if pinned !== ''}
			<section class="native" data-part="plan-native" aria-label="Approved plan">
				<p class="progress" data-part="plan-progress">Approved plan · pinned</p>
				<div class="pinned" data-part="plan-pinned"><Markdown text={pinned} /></div>
			</section>
		{/if}
		{#if tasks.length > 0}
			<section class="native" data-part="plan-native" aria-label="Task list">
				{#if goal !== null}
					<dl class="goal" data-part="plan-goal pairs" aria-label="Goal">
						<dt>Goal</dt>
						<dd>{goal.request}</dd>
						<dt>Top quality</dt>
						<dd>{goal.quality}</dd>
						<dt>Checked by</dt>
						<dd>{goal.check}</dd>
						{#if compared !== null}
							<dt>Compared with it</dt>
							<dd>{compared}</dd>
						{/if}
					</dl>
				{/if}
				<p class="progress" data-part="plan-progress">Tasks · {progressLabel(tasks)}</p>
				<TaskListView items={tasks} ended={ending !== null && ending.card !== null} />
			</section>
		{/if}
		{#each left as group (group.title)}
			<section class="native" data-part="plan-native" aria-label={group.title}>
				<p class="progress" data-part="plan-progress">{group.title}</p>
				<ul class="rest" data-part="plan-left list">
					{#each group.rows as row, i (i)}
						<li data-part="plan-left-row row">
							{row.label === '' ? '' : `${row.label}: `}{#if row.code}<code data-part="plan-command code">{row.text}</code>{:else}{row.text}{/if}
							{#if row.reason}<small data-part="task-detail">{row.reason}</small>{/if}
						</li>
					{/each}
				</ul>
			</section>
		{/each}
	{:else if remoteName !== null}
		<EmptyState align="start" body={staysOnCopy(remoteName)} />
	{:else if !hasPlan}
		{#if jobs.length === 0 && workerCount === 0 && !hasRules}
			<EmptyState align="start" title="No active plan or tasks" />
		{/if}
	{:else}
		{#if grok.planEntries.length > 0}
			<ol class="entries" data-part="plan-entries list">
				{#each grok.planEntries as entry, i (i)}
					<li>
						<span class="status" data-part="plan-status">{entry.status ?? 'pending'}</span>
						{entry.content}
					</li>
				{/each}
			</ol>
		{/if}
		{#if grok.planMarkdown}
			<pre class="md" data-part="plan-md code">{grok.planMarkdown}</pre>
		{/if}
		<div class="actions" data-part="plan-actions actions">
			<input
				class="note"
				data-part="plan-note field"
				type="text"
				placeholder="Optional revision note"
				bind:value={comment}
			/>
			<button type="button" class="go" data-part="plan-go button button-primary" onclick={approve}>Approve plan</button>
		</div>
	{/if}
</div>

<style>
	.plan {
		height: 100%;
		overflow-y: auto;
		padding: var(--space-3);
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
	}
	.native {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}
	/* Below the names of the tasks, which have a mark before them. Not called "left": on a phone
	   the shell hides what a split pane calls so. */
	.rest {
		margin: 0 0 0 calc(1em + var(--space-2));
		padding: 0;
		list-style: none;
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		font-size: var(--text-sm);
	}
	.rest li {
		overflow-wrap: anywhere;
	}
	.rest :is(code, small) {
		font-size: 0.75rem;
	}
	.rest small {
		display: block;
		color: var(--color-ink-muted);
		white-space: pre-line;
	}
	.pinned {
		font-size: var(--text-sm);
		overflow-wrap: anywhere;
	}
	.progress {
		margin: 0;
		color: var(--color-ink-muted);
		font-size: var(--text-sm);
	}
	.goal {
		margin: 0 0 var(--space-2);
		display: grid;
		grid-template-columns: max-content 1fr;
		gap: var(--space-1) var(--space-2);
		font-size: var(--text-sm);
	}
	.goal dt {
		color: var(--color-ink-muted);
	}
	.goal dd {
		margin: 0;
		overflow-wrap: anywhere;
	}
	.jobs {
		margin: 0;
		padding: 0;
		list-style: none;
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		font-size: var(--text-sm);
	}
	.job {
		display: flex;
		align-items: baseline;
		gap: var(--space-2);
		min-width: 0;
	}
	.command {
		flex: 1;
		min-width: 0;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
		font-family: var(--font-mono);
	}
	.id {
		color: var(--color-ink-muted);
		font-size: 0.75rem;
	}
	.entries {
		margin: 0;
		padding-left: 1.2rem;
		font-size: var(--text-sm);
	}
	.status {
		color: var(--color-ink-muted);
		margin-right: 0.4rem;
		font-size: 0.75rem;
		text-transform: var(--label-case);
	}
	.md {
		white-space: pre-wrap;
		font-size: var(--text-sm);
		margin: 0;
		font-family: var(--font-mono);
	}
	.actions {
		display: flex;
		gap: var(--space-2);
	}
	.note {
		flex: 1;
		background: var(--color-lifted);
		border: 1px solid var(--color-hairline);
		color: inherit;
		padding: 6px 8px;
		border-radius: var(--radius-md);
	}
	.go {
		background: var(--color-primary);
		color: var(--color-on-primary);
		border: 0;
		border-radius: var(--radius-md);
		padding: 6px 10px;
		cursor: pointer;
	}
</style>
