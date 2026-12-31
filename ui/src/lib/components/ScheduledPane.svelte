<script lang="ts">
	// Scheduled rail surface (TD-3805, TD-3810, TD-3811, TD-3813, TD-3814).
	//
	// Lists persisted jobs and creates, edits, pauses, deletes, and runs them
	// through protocol verbs. Draft fields, not NL. Run now fires one job; the
	// tick still owns the schedule. Edit loads the row; a cadence job's armed
	// slot stays off the form so Save does not send it back. History on a card
	// is that job's run log, not the single receipt on the row. A job can pin
	// a preset and an engine so it does not follow the window.
	import {
		cancelEdit,
		createJob,
		deleteScheduledJob,
		dismissDeleted,
		editJob,
		parseJobRequest,
		pauseJob,
		refusedJobField,
		restoreJob,
		runJob,
		saveEdit,
		scheduled,
		setAllowSkipAll,
		setDraftField,
		setJobChoice,
		setParseText,
		stopJob,
	} from '../scheduled.svelte.js';
	import {
		jobActivity,
		jobFailed,
		jobFinished,
		jobFormCopy,
		jobMeta,
		jobMissed,
		jobCard,
		jobLeft,
		jobSkipped,
		jobSpent,
		jobWaiting,
		jobsEmptyCopy,
		sessionMissingCopy,
		workspaceSuggestions,
	} from '../scheduled';
	import { onDestroy, tick, untrack } from 'svelte';
	import { FOLDER_FIELD, pickPath } from '../pick-folder';
	import { above, tickClosed } from '../chat-permissions.svelte.js';
	import { endsFree, jobChoice } from '../job-permissions';
	import type { JobEntry } from '../protocol';
	import { showHome } from '../projects.svelte.js';
	import { findOrFetchSession, selectRow } from '../sessions.svelte.js';
	import { visibleRecents, workspaces } from '../workspaces.svelte.js';
	import { workspaceName } from '../session-status.svelte.js';
	import { settings } from '../settings.svelte.js';
	import AlertChannelNote from './AlertChannelNote.svelte';
	import EmptyState from './EmptyState.svelte';
	import Icon from './Icon.svelte';
	import JobPermissions from './JobPermissions.svelte';
	import ScheduledCalendarField from './ScheduledCalendarField.svelte';
	import ScheduledFieldError from './ScheduledFieldError.svelte';
	import ScheduledGraceField from './ScheduledGraceField.svelte';
	import ScheduledMaxRunField from './ScheduledMaxRunField.svelte';
	import SheetGroup from './SheetGroup.svelte';
	import ScheduledHistory from './ScheduledHistory.svelte';
	import ScheduledRetriesField from './ScheduledRetriesField.svelte';
	import ScheduledThenField from './ScheduledThenField.svelte';
	import ScheduledPinFields from './ScheduledPinFields.svelte';
	import ScheduledTemplateFields from './ScheduledTemplateFields.svelte';
	import { states } from '../looks/parts';

	let empty = $derived(jobsEmptyCopy());
	let editing = $derived(scheduled.editingId !== null);
	let edited = $derived(scheduled.items.find((row) => row.id === scheduled.editingId));
	let missing = $state<Record<string, true>>({});
	let undoable = $derived(scheduled.deleted.filter((row) => scheduled.restorable.includes(row.id)));

	// The second click of a double click is not a second job. It can land
	// after the first was answered, on a form that is empty again.
	function submit(event: MouseEvent): void {
		if (event.detail > 1) return;
		if (editing) saveEdit();
		else createJob();
	}
	let hasAdvanced = $derived(
		scheduled.draft.next_run.trim() !== '' ||
			scheduled.draft.grace.trim() !== '' ||
			scheduled.draft.retries.trim() !== '' ||
			scheduled.draft.max_run.trim() !== '' ||
			scheduled.draft.then.trim() !== '' ||
			scheduled.draft.skip_calendar.trim() !== '' ||
			scheduled.draft.skip_match.trim() !== '' ||
			scheduled.draft.preset.trim() !== '' ||
			scheduled.draft.engine !== '' ||
			scheduled.templateId !== '' ||
			scheduled.templatesNotice !== null,
	);

	// The person's click decides. It opens by itself only when a job, a
	// template or a described job brings something that is in there (TD-5537).
	let advancedOpen = $state(false);
	// Kept here too: the group goes while its only job runs again.
	let finishedOpen = $state(false);
	$effect(() => {
		void scheduled.editingId;
		void scheduled.templateId;
		if (hasAdvanced) advancedOpen = true;
	});

	// A refused form: show the part the field is in, and put the cursor there.
	// Once for each refusal, not again while the person corrects a field.
	const PLAIN_FIELDS = new Set([
		'workspace',
		'instruction',
		'cadence',
		'deliver_to',
		'email_to',
	]);
	let form = $state<HTMLElement | null>(null);
	$effect(() => {
		if (scheduled.refusals === 0) return;
		untrack(() => {
			if (Object.keys(scheduled.fieldErrors).some((name) => !PLAIN_FIELDS.has(name))) advancedOpen = true;
		});
		void tick().then(() => form?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus());
	});

	let finished = $derived(scheduled.items.filter(jobFinished));
	let current = $derived(scheduled.items.filter((row) => !jobFinished(row)));

	// ARTSCHED-01: the rail's list can lag a run's new session; ask the
	// daemon before saying it is gone.
	async function openSession(sessionId: string | null): Promise<void> {
		if (sessionId === null || sessionId === '') return;
		if (!(await findOrFetchSession(sessionId))) {
			missing = { ...missing, [sessionId]: true };
			return;
		}
		selectRow(sessionId);
		showHome();
	}
	let formCopy = $derived(jobFormCopy(editing));

	// The jobs and the form need room to stand beside each other. Where there is
	// none, one of them shows at a time (TD-5567, in Classic too since TD-5575):
	// the jobs first, the form with a way back. The size decides, in the styles.
	let pane = $state<HTMLElement | null>(null);
	let turned = false;
	$effect(() => {
		const page = scheduled.page;
		if (!turned) {
			turned = true;
			return;
		}
		void tick().then(() => {
			const turn = pane?.querySelector<HTMLElement>(`[data-page-turn="${page}"]`);
			if (turn != null && turn.getClientRects().length > 0) turn.focus();
		});
	});
	onDestroy(() => (scheduled.page = 'list'));

	let known = $derived(
		workspaceSuggestions(
			workspaces.pinned,
			visibleRecents().map((r) => r.path),
		),
	);

	// Same native dialog the wizard and title bar use; a typed path still works.
	async function browse(): Promise<void> {
		const chosen = await pickPath({ directory: true }, FOLDER_FIELD);
		if (chosen !== null) setDraftField('workspace', chosen);
	}
</script>

{#snippet card(row: JobEntry)}
	{@const end = jobCard(row)}
	<div
		class="card"
		data-part="scheduled-card card"
		class:card-failed={jobFailed(row) || end === 'not_finished'}
		class:card-missed={jobMissed(row)}
		class:card-skipped={jobSkipped(row)}
		class:card-waiting={jobWaiting(row)}
		class:card-needs-you={end === 'needs_you'}
		data-state={states({ failed: jobFailed(row) || end === 'not_finished', missed: jobMissed(row), skipped: jobSkipped(row), waiting: jobWaiting(row), 'needs-you': end === 'needs_you' })}
	>
		<span class="card-name" data-part="scheduled-card-name">{row.instruction}</span>
		{#if row.origin === 'agent'}
			<span class="card-origin" data-part="scheduled-card-origin">Proposed by the agent</span>
			{#if settings.chatPermissions}
				<JobPermissions
					choice={jobChoice(row)}
					origin="agent"
					job={row.instruction.split('\n')[0]}
					onpick={(choice) => setJobChoice(row.id, choice)}
				/>
			{:else}
				<!-- An older engine knows only whether the job follows the switch for all chats. -->
				{@const why = row.allow_skip_all ? '' : tickClosed()}
				<label class="card-tick" data-part="scheduled-card-tick check-label">
					<input
						data-part="checkbox"
						type="checkbox"
						checked={row.allow_skip_all ?? false}
						disabled={why !== ''}
						onchange={(e) => setAllowSkipAll(row.id, e.currentTarget.checked)}
					/>
					Run without approval prompts
				</label>
				{#if why}<span class="card-tick" data-part="scheduled-hint hint">{why}</span>{/if}
			{/if}
		{/if}
		<span class="card-meta" data-part="scheduled-card-meta">{jobMeta(row, undefined, scheduled.items)}</span>
		<span class="card-path" data-part="scheduled-card-path">{row.workspace}</span>
		<span
			class="card-run"
			data-part="scheduled-card-run"
			class:run-failed={(jobFailed(row) || end === 'not_finished') && !row.running}
			class:run-missed={jobMissed(row) && !row.running}
			class:run-skipped={jobSkipped(row) && !row.running}
			class:run-waiting={jobWaiting(row) && !row.running}
			class:run-needs-you={end === 'needs_you' && !row.running}
			data-state={states({ failed: (jobFailed(row) || end === 'not_finished') && !row.running, missed: jobMissed(row) && !row.running, skipped: jobSkipped(row) && !row.running, waiting: jobWaiting(row) && !row.running, 'needs-you': end === 'needs_you' && !row.running })}>{jobActivity(row)}</span
		>
		{#if row.last_summary}
			<p class="card-summary" data-part="scheduled-card-summary">{row.last_summary}</p>
		{/if}
		<ScheduledHistory jobId={row.id} />
		{#if (jobWaiting(row) || jobLeft(row)) && row.last_session_id}
			{#if missing[row.last_session_id]}
				<p class="gone" data-part="scheduled-gone">{sessionMissingCopy()}</p>
			{:else}
				<button
					class="action"
					data-part="scheduled-action button"
					type="button"
					aria-label={`Open session: last run of ${row.instruction.split("\n")[0]}`}
					onclick={() => openSession(row.last_session_id)}
				>
					Open session
				</button>
			{/if}
		{/if}
		<div class="actions" data-part="scheduled-actions actions">
			<button class="action" data-part="scheduled-action button" type="button" onclick={() => editJob(row.id)}>Edit</button>
			<button
				class="action"
				data-part="scheduled-action button"
				type="button"
				disabled={row.running}
				onclick={() => runJob(row.id)}
			>
				{jobSpent(row) ? 'Run again' : 'Run now'}
			</button>
			{#if !jobSpent(row)}
				<button class="action" data-part="scheduled-action button" type="button" onclick={() => pauseJob(row.id)}>
					{row.paused ? 'Resume' : 'Pause'}
				</button>
			{/if}
			<button class="action action-danger" data-part="scheduled-action button button-danger" type="button" onclick={() => deleteScheduledJob(row.id)}>
				Delete
			</button>
			{#if row.running}
				<!-- Not in Run now's place: a double click there would start and stop. -->
				<button
					class="action"
					data-part="scheduled-action button"
					type="button"
					disabled={row.stopping}
					onclick={() => stopJob(row.id)}
				>
					Stop
				</button>
			{/if}
		</div>
		{#if row.paused && !jobSpent(row)}
			<AlertChannelNote />
		{/if}
	</div>
{/snippet}

<div class="pane" data-part="scheduled-pane" data-page={scheduled.page} bind:this={pane}>
	<section class="list-col" data-part="scheduled-list-col" aria-label="Scheduled">
		<h1 class="title" data-part="scheduled-title title">Scheduled</h1>
		<p class="lede" data-part="scheduled-lede hint">Jobs run on a schedule.</p>
		<button class="action turn" data-part="scheduled-action page-turn button button-primary" data-page-turn="list" type="button" onclick={() => (scheduled.page = 'form')}>
			{formCopy.title}
		</button>
		{#if scheduled.unreadable > 0}
			<p class="unreadable" data-part="scheduled-unreadable notice" role="status">
				{scheduled.unreadable === 1 ? '1 scheduled job' : `${scheduled.unreadable} scheduled jobs`}
				in scheduler/jobs.json could not be read by this version and
				{scheduled.unreadable === 1 ? 'was' : 'were'} skipped. Nothing was deleted.
			</p>
		{/if}
		<div class="undo" data-part="scheduled-undo notice" role="status">
			{#each undoable as row (row.id)}
				<div class="undo-line" data-part="scheduled-undo-line">
					<span class="undo-name" data-part="scheduled-undo-name">Deleted “{row.name}”</span>
					<button class="action" data-part="scheduled-action button" type="button" onclick={() => restoreJob(row.id)}>Undo</button>
					<button
						class="undo-close"
						data-part="scheduled-undo-close icon-button"
						type="button"
						aria-label="Dismiss"
						onclick={() => dismissDeleted(row.id)}
					>
						<Icon name="x" size={14} />
					</button>
				</div>
			{/each}
		</div>
		{#if scheduled.items.length === 0}
			<EmptyState align="start" body={empty} />
		{:else}
			{#if current.length > 0}
				<ul class="list" data-part="scheduled-list list">
					{#each current as row (row.id)}
						<li>{@render card(row)}</li>
					{/each}
				</ul>
			{/if}
			{#if finished.length > 0}
				<details class="finished" data-part="scheduled-finished fold" bind:open={finishedOpen}>
					<summary data-part="fold-summary">Finished ({finished.length})</summary>
					<ul class="list" data-part="scheduled-list list">
						{#each finished as row (row.id)}
							<li>{@render card(row)}</li>
						{/each}
					</ul>
				</details>
			{/if}
		{/if}
	</section>
	<section class="form-col" data-part="scheduled-form-col" bind:this={form} aria-label={editing ? 'Edit scheduled job' : 'New scheduled job'}>
		<button class="action turn" data-part="scheduled-action page-back button" data-page-turn="form" type="button" onclick={() => (scheduled.page = 'list')}>
			<Icon name="chevron-left" size={14} />
			All jobs
		</button>
		<h2 class="form-title" data-part="scheduled-form-title">{formCopy.title}</h2>
		<p class="lede" data-part="scheduled-lede hint">{formCopy.lede}</p>
		<SheetGroup>
			<label class="field" data-part="scheduled-field form-field">
				<span data-part="field-label">Describe the job</span>
				<textarea
					data-part="field"
					rows="2"
					value={scheduled.parseText}
					oninput={(e) => setParseText(e.currentTarget.value)}
					placeholder="every 2 hours in /home/me/proj summarize the inbox deliver to slack"
				></textarea>
			</label>
			<button class="action" data-part="scheduled-action button" type="button" onclick={() => parseJobRequest()}>Parse</button>
		</SheetGroup>
		<SheetGroup>
			<label class="field" data-part="scheduled-field form-field">
				<span data-part="field-label">Workspace</span>
				<span class="row" data-part="scheduled-row">
					<input
						data-part="field"
						{...refusedJobField('workspace')}
						type="text"
						list="scheduled-workspaces"
						value={scheduled.draft.workspace}
						oninput={(e) => setDraftField('workspace', e.currentTarget.value)}
						placeholder="~/Documents/project"
					/>
					<button class="action" data-part="scheduled-action button" type="button" onclick={browse}>Browse…</button>
				</span>
				<datalist id="scheduled-workspaces">
					{#each known as path (path)}
						<option value={path} label={workspaceName(path)}></option>
					{/each}
				</datalist>
			</label>
			<ScheduledFieldError name="workspace" />
			<label class="field" data-part="scheduled-field form-field">
				<span data-part="field-label">Instruction</span>
				<textarea
					data-part="field"
					{...refusedJobField('instruction')}
					rows="3"
					value={scheduled.draft.instruction}
					oninput={(e) => setDraftField('instruction', e.currentTarget.value)}
				></textarea>
			</label>
			<ScheduledFieldError name="instruction" />
			<label class="field" data-part="scheduled-field form-field">
				<span data-part="field-label">Cadence</span>
				<input
					data-part="field"
					{...refusedJobField('cadence')}
					type="text"
					value={scheduled.draft.cadence}
					oninput={(e) => setDraftField('cadence', e.currentTarget.value)}
					placeholder="weekdays at 7:45"
				/>
				<span class="hint" data-part="scheduled-hint hint">e.g. weekdays at 7:45 · every 2 hours · 45 7 * * 1-5</span>
			</label>
			<ScheduledFieldError name="cadence" />
			<label class="field" data-part="scheduled-field form-field">
				<span data-part="field-label">Deliver to</span>
				<select
					data-part="field"
					{...refusedJobField('deliver_to')}
					value={scheduled.draft.deliver_to}
					onchange={(e) =>
						setDraftField('deliver_to', e.currentTarget.value as typeof scheduled.draft.deliver_to)}
				>
					<option value="window">window</option>
					<option value="slack">slack</option>
					<option value="ntfy">ntfy</option>
					<option value="email">email</option>
				</select>
			</label>
			<ScheduledFieldError name="deliver_to" />
			{#if scheduled.draft.deliver_to === 'email'}
				<label class="field" data-part="scheduled-field form-field">
					<span data-part="field-label">Email address</span>
					<input
						data-part="field"
						{...refusedJobField('email_to')}
						type="email"
						value={scheduled.draft.email_to}
						oninput={(e) => setDraftField('email_to', e.currentTarget.value)}
						placeholder="owner@example.com"
					/>
				</label>
				<ScheduledFieldError name="email_to" />
			{/if}
			{#if settings.chatPermissions}
				<JobPermissions
					choice={scheduled.draft.permissions}
					origin={edited?.origin}
					ends={edited !== undefined && endsFree(scheduled.draft, edited, above().mayFree)}
					onpick={(choice) => setDraftField('permissions', choice)}
				/>
			{/if}
			<details class="advanced-fold" data-part="scheduled-advanced-fold fold" bind:open={advancedOpen}>
				<summary data-part="fold-summary">Advanced options</summary>
				<div class="advanced-body" data-part="scheduled-advanced-body">
					<ScheduledTemplateFields />
					<label class="field" data-part="scheduled-field form-field">
						<span data-part="field-label">Next run</span>
						<input
							data-part="field"
							{...refusedJobField('next_run')}
							type="text"
							value={scheduled.draft.next_run}
							oninput={(e) => setDraftField('next_run', e.currentTarget.value)}
						/>
					</label>
					<ScheduledFieldError name="next_run" />
					<ScheduledGraceField />
					<ScheduledRetriesField />
					<ScheduledMaxRunField />
					<ScheduledThenField />
					<ScheduledCalendarField />
					<ScheduledPinFields />
				</div>
			</details>
		</SheetGroup>
		{#if scheduled.error !== null}
			<p class="error" data-part="scheduled-error error" role="alert">{scheduled.error}</p>
		{/if}
		<div class="row" data-part="scheduled-row">
			<button class="action create" data-part="scheduled-action button" type="button" onclick={submit}>
				{formCopy.submit}
			</button>
			{#if editing}
				<button class="action" data-part="scheduled-action button" type="button" onclick={() => cancelEdit()}>Cancel</button>
			{/if}
		</div>
		{#if !editing}
			<AlertChannelNote />
		{/if}
	</section>
</div>

<style>
	.card-origin {
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		color: var(--color-ink-secondary);
	}

	.card-tick {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.pane {
		display: flex;
		height: 100%;
		min-height: 0;
		background: var(--color-ground);
	}

	.list-col,
	.form-col {
		min-width: 0;
		min-height: 0;
		overflow: auto;
	}

	.turn {
		display: none;
	}

	/* One column at a time where two do not fit. */
	.pane {
		container: columns / inline-size;
	}

	@container columns (max-width: 559px) {
		.turn {
			display: inline-flex;
			align-items: center;
			align-self: flex-start;
			gap: var(--space-1);
		}

		[data-page='list'] > .form-col,
		[data-page='form'] > .list-col {
			display: none;
		}

		[data-page] > .list-col,
		[data-page] > .form-col {
			flex: 1 1 auto;
			border: 0;
		}
	}

	.list-col {
		flex: 1;
		padding: var(--space-8) var(--space-6);
		border-right: var(--border-width) solid var(--color-hairline);
	}

	.form-col {
		flex: 0 0 20rem;
		padding: var(--space-8) var(--space-6);
		display: flex;
		flex-direction: column;
		gap: var(--space-4);
		/* A refused field's words sit under it, not midway to the next one. */
		--field-error-gap: calc(-1 * var(--space-3));
	}

	.title,
	.form-title {
		margin: 0;
		font-family: var(--font-display);
		font-weight: var(--weight-title);
		letter-spacing: var(--tracking-display);
		line-height: var(--leading-tight);
		color: var(--color-ink);
	}

	.title {
		font-size: var(--text-3xl);
	}

	.form-title {
		font-size: var(--text-xl);
		font-weight: var(--weight-medium);
	}

	.lede {
		margin: var(--space-3) 0 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	/* Sits beside Create so a rejected save is read where it was made; the
	   daemon's message can carry a long path, so it must wrap. */
	.error {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-err);
		overflow-wrap: anywhere;
		white-space: pre-wrap;
	}

	.row {
		display: flex;
		gap: var(--space-2);
	}

	.row input {
		flex: 1;
		min-width: 0;
	}

	.hint {
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	/* In view however far down the list the deleted card was. */
	.undo {
		position: sticky;
		top: calc(-1 * var(--space-8));
		z-index: 1;
		display: flex;
		flex-direction: column;
		background: var(--color-ground);
	}

	.undo-line {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		padding: var(--space-3) 0;
		border-bottom: var(--border-width) solid var(--color-hairline);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.undo-name {
		flex: 1;
		min-width: 0;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.undo-close {
		display: inline-flex;
		border: none;
		background: transparent;
		color: var(--color-ink-secondary);
		padding: var(--space-1);
		cursor: pointer;
	}

	.undo-close:hover {
		color: var(--color-ink);
	}

	.list {
		list-style: none;
		margin: var(--space-6) 0 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.card {
		display: flex;
		flex-direction: column;
		gap: 1px;
		width: 100%;
		text-align: left;
		border: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
		border-radius: var(--radius-md);
		padding: var(--space-3) var(--space-4);
		color: var(--color-ink);
	}

	.card-name {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
	}

	.card-meta,
	.card-path,
	.card-run {
		font-size: var(--text-xs);
		font-family: var(--font-mono);
		color: var(--color-ink-secondary);
	}

	.card-run {
		margin-top: var(--space-1);
		color: var(--color-ink-muted);
	}

	.run-failed {
		color: var(--color-err);
	}

	.card-failed {
		border-color: var(--color-err);
	}

	/* Missed is a skipped slot, not a turn that failed. Warn, not the error red.
	   A job that needs the person did not fail either. */
	.run-needs-you,
	.run-missed {
		color: var(--color-warn);
	}

	.card-needs-you,
	.card-missed {
		border-color: var(--color-warn);
	}

	/* Waiting is an approval card, not a failed or skipped turn. */
	.run-waiting {
		color: var(--color-live-ink);
	}

	.card-waiting {
		border-color: var(--color-ask);
	}

	/* A calendar block is expected. It is not a late slot and not a failure. */
	.run-skipped {
		color: var(--color-ink-secondary);
	}

	.card-skipped {
		border-color: var(--color-ink-secondary);
	}

	.gone {
		margin: var(--space-1) 0 0;
		font-size: var(--text-xs);
		color: var(--color-err);
	}

	/* The last summary is the only place a scheduled run's output is
	   readable in the window; clamp it so one long turn cannot push the
	   rest of the list off-screen. */
	.card-summary {
		margin: var(--space-1) 0 0;
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		white-space: pre-wrap;
		overflow-wrap: anywhere;
		display: -webkit-box;
		-webkit-line-clamp: 3;
		line-clamp: 3;
		-webkit-box-orient: vertical;
		overflow: hidden;
	}

	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
		margin-top: var(--space-2);
	}

	.action {
		border: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
		color: var(--color-ink);
		border-radius: var(--radius-md);
		padding: var(--space-1) var(--space-3);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		cursor: pointer;
	}

	.action:hover:not(:disabled) {
		background: var(--color-sunken);
	}

	.action:disabled {
		opacity: 0.5;
		cursor: default;
	}

	.action-danger {
		color: var(--color-err);
	}

	.create {
		align-self: flex-start;
	}

	.field {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.field input,
	.field textarea,
	.field select {
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		padding: var(--space-2) var(--space-3);
	}
	.unreadable {
		margin: 0 0 var(--space-3);
		color: var(--color-warn, var(--color-err));
	}

	.finished {
		margin-top: var(--space-4);
	}

	.finished summary {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		cursor: pointer;
	}

	.finished summary:hover {
		color: var(--color-ink);
	}

	.finished .list {
		margin-top: var(--space-3);
	}

	.advanced-fold {
		border-top: var(--border-width) solid var(--color-hairline);
		padding-top: var(--space-3);
	}

	.advanced-fold summary {
		cursor: pointer;
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-ink-secondary);
		list-style: revert;
	}

	.advanced-fold summary:hover {
		color: var(--color-ink);
	}

	.advanced-body {
		display: flex;
		flex-direction: column;
		gap: var(--space-4);
		margin-top: var(--space-3);
	}
</style>
