// Scheduled rail store (TD-3805, TD-3810, TD-3811, TD-3813, TD-3814).
//
// Data-dir jobs from `job_list`. Create / edit / pause / delete / run send
// protocol verbs; the daemon talks to the store. Run now starts a turn.
// The tick still owns the schedule. Edit loads a row into the draft; the
// daemon keeps the run receipt because the save carries the existing id.
// History is a separate log: opening a disclosure asks for `list_job_runs`,
// and an open one is asked again when that job's `last_run` moves, or
// when the receipt's status or summary changes under the same stamp
// (a parked approval settling does not move `last_run`).

import { onEvent, sendToDaemon } from "./connection-status.svelte.js";
import { refusedAttrs, type RefusedAttrs } from "./field-error";
import { claimInline } from "./inline-errors";
import { choiceFields, type JobChoice } from "./job-permissions";
import { newMessageId } from "./message-outbox";
import { showScheduled } from "./projects.svelte.js";
import type {
	ClientMessageUnion,
	DaemonEventUnion,
	JobEntry,
	JobRunEntry,
	JobTemplateEntry,
} from "./protocol";
import {
	draftFromJob,
	emptyDraft,
	saveFromDraft,
	saveFromEdit,
	saveFromJob,
	viewerTimeZone,
	type JobDraftFields,
} from "./scheduled";
import {
	applyTemplateEvent,
	draftFromTemplate,
	saveTemplateFromDraft,
	type TemplateFlags,
} from "./scheduled-template";

/** One "Deleted …" line. The name is all it shows; the engine has the job. */
export interface DeletedJob {
	id: string;
	name: string;
}

export const scheduled = $state({
	items: [] as JobEntry[],
	/** ARTSCHED-32: jobs in the file this version cannot read (kept, not shown). */
	unreadable: 0,
	loading: false,
	/** Ids of deleted jobs the engine can still bring back (TD-5533). */
	restorable: [] as string[],
	/** The jobs this window deleted, oldest first, until undone or dismissed. */
	deleted: [] as DeletedJob[],
	error: null as string | null,
	/** Why the form was refused, by the field at fault (TD-5537). */
	fieldErrors: {} as Record<string, string>,
	/** Goes up when `fieldErrors` is set, so the pane moves the cursor once. */
	refusals: 0,
	/** Which of the two columns shows where only one fits (TD-5567). */
	page: "list" as "list" | "form",
	draft: emptyDraft(null),
	parseText: "",
	editingId: null as string | null,
	/** Job ids whose History disclosure is open. */
	historyOpen: {} as Record<string, boolean>,
	/** `last_run` the open disclosure was last fetched against. Null is "never run". */
	historySeen: {} as Record<string, string | null>,
	/** Status and summary fetched against, so a parked run settling refetches. */
	historyMark: {} as Record<string, string | null>,
	/** Runs by job id, newest first. Absent until `job_runs` arrives. */
	runs: {} as Record<string, JobRunEntry[]>,
	/** Built-ins first, then the user's templates (TD-3816). */
	templates: [] as JobTemplateEntry[],
	/** Id of the template currently filling the draft. `""` is none. */
	templateId: "",
	/** Name for Save as template. Cleared only after that save is acked. */
	templateName: "",
	/** Why the user's own templates are not listed (UPGRADE-02), or null. */
	templatesNotice: null as string | null,
});

let started = false;
let stopEvents: (() => void) | null = null;
// An edit-save is in flight. The daemon acks with `job_list`, which is the
// only signal that it took the draft — clearing the form before that would
// throw away the user's text on a validation error.
let savePending = false;
/** The form as Edit filled it, so a save knows which fields the person changed. */
let opened = emptyDraft(null);
// The form's own save is unanswered, so a refusal is about its fields and not
// about a Pause or a Run now on a card.
let formSent = false;
// The id the new job in the form will have (TD-5533). The same form sent
// twice is then the same job to the engine, and the list that holds this id
// is the answer to the Create. Any other list is a run starting or ending.
let draftId = newMessageId();
// Separate from savePending. A template save must not arm the job-list
// reset, or the ack for an unrelated job list would wipe the form.
const templateFlags: TemplateFlags = {
	templateSavePending: false,
	awaitingSource: false,
};

function ensureStarted(): void {
	if (started) return;
	started = true;
	stopEvents = onEvent(reduce);
}

export function startScheduled(): () => void {
	ensureStarted();
	return () => {
		started = false;
		stopEvents?.();
		stopEvents = null;
	};
}

export function resetScheduled(): void {
	started = false;
	savePending = false;
	formSent = false;
	draftId = newMessageId();
	scheduled.restorable = [];
	scheduled.deleted = [];
	scheduled.page = "list";
	templateFlags.templateSavePending = false;
	templateFlags.awaitingSource = false;
	stopEvents?.();
	stopEvents = null;
	scheduled.items = [];
	scheduled.loading = false;
	clearErrors();
	scheduled.draft = emptyDraft(null);
	scheduled.parseText = "";
	scheduled.editingId = null;
	scheduled.historyOpen = {};
	scheduled.historySeen = {};
	scheduled.historyMark = {};
	scheduled.runs = {};
	scheduled.templates = [];
	scheduled.templateId = "";
	scheduled.templateName = "";
	scheduled.templatesNotice = null;
}

function clearErrors(): void {
	scheduled.error = null;
	scheduled.fieldErrors = {};
}

/** The id of the words beside field *name* of the job form. */
export function jobErrorId(name: string): string {
	return `job-error-${name}`;
}

/** Attributes that tie field *name* to the reason it was refused, if it was. */
export function refusedJobField(name: string): RefusedAttrs {
	return refusedAttrs(jobErrorId(name), scheduled.fieldErrors[name]);
}

/** Fields the form shows a control for; a refusal of any other is one line. */
const FORM_FIELDS = new Set([...Object.keys(emptyDraft(null)), "name"]);

/** Put each reason beside its field, and any that has none on the line below. */
export function refuseForm(message: string, fields: Record<string, string> = {}): void {
	const known = Object.entries(fields).filter(([name]) => FORM_FIELDS.has(name));
	scheduled.fieldErrors = Object.fromEntries(known);
	const placed = known.length > 0 && known.length === Object.keys(fields).length;
	scheduled.error = placed ? null : message;
	if (known.length > 0) scheduled.refusals += 1;
}

function freshDraft(): JobDraftFields {
	// Keep the workspace: the next job is usually in the same folder,
	// whether the last one was created or just edited.
	return emptyDraft(scheduled.draft.workspace || null);
}

/** Ask the daemon for the job list. Prefills workspace when the draft is empty. */
export function refreshJobs(workspaceHint?: string | null): void {
	ensureStarted();
	if (workspaceHint && scheduled.draft.workspace === "") {
		scheduled.draft = { ...scheduled.draft, workspace: workspaceHint };
	}
	scheduled.loading = true;
	clearErrors();
	sendToDaemon({ type: "list_jobs" });
	sendToDaemon({ type: "list_job_templates" });
}

export function setDraftField<K extends keyof JobDraftFields>(
	key: K,
	value: JobDraftFields[K],
): void {
	scheduled.draft = { ...scheduled.draft, [key]: value };
	// Cadence and Next run are one choice, so a change to either answers both.
	forgetError(...(key === "cadence" || key === "next_run" ? ["cadence", "next_run"] : [key]));
}

/** Drop the words beside a field once the person changes it. */
function forgetError(...names: string[]): void {
	if (!names.some((name) => name in scheduled.fieldErrors)) return;
	const left = Object.entries(scheduled.fieldErrors).filter(([name]) => !names.includes(name));
	scheduled.fieldErrors = Object.fromEntries(left);
}

export function setParseText(value: string): void {
	scheduled.parseText = value;
}

/** Send, and show the page as busy until the answer: with the daemon away there is none. */
function request(msg: ClientMessageUnion): boolean {
	ensureStarted();
	clearErrors();
	scheduled.loading = sendToDaemon(msg);
	return scheduled.loading;
}

/** Ask the daemon to fill the draft from NL. Does not save. */
export function parseJobRequest(): boolean {
	return request({ type: "parse_job", text: scheduled.parseText });
}

export function createJob(): boolean {
	formSent = request({ ...saveFromDraft(scheduled.draft), id: draftId });
	return formSent;
}

/** Load a row into the form. Run now, Pause and Delete keep working. */
export function editJob(jobId: string): boolean {
	const job = scheduled.items.find((row) => row.id === jobId);
	if (job === undefined) return false;
	ensureStarted();
	// A save already in flight belongs to the previous draft. Letting its
	// ack land must not wipe the row just loaded.
	savePending = false;
	formSent = false;
	clearErrors();
	scheduled.editingId = job.id;
	scheduled.templateId = "";
	scheduled.draft = draftFromJob(job);
	opened = draftFromJob(job);
	scheduled.page = "form";
	return true;
}

/** Leave edit mode and restore the empty new-job draft. */
export function cancelEdit(): void {
	if (scheduled.editingId === null) return;
	savePending = false;
	formSent = false;
	scheduled.page = "list";
	scheduled.editingId = null;
	scheduled.templateId = "";
	clearErrors();
	scheduled.draft = freshDraft();
}

/** Save the row in the form. The id is what keeps the receipt. */
export function saveEdit(): boolean {
	const id = scheduled.editingId;
	if (id === null) return false;
	const job = scheduled.items.find((row) => row.id === id);
	if (job === undefined) return false;
	const sent = request(saveFromEdit(scheduled.draft, job, viewerTimeZone(), opened));
	if (sent) savePending = true;
	formSent = sent;
	return sent;
}

export function pauseJob(jobId: string): boolean {
	const job = scheduled.items.find((row) => row.id === jobId);
	if (job === undefined) return false;
	if (!job.paused) {
		return request({ type: "save_job", id: job.id, paused: true });
	}
	return request(saveFromJob(job, false));
}

/** TD-5263: let an agent-proposed job run under skip-all, or not. Keeps its pause. */
export function setAllowSkipAll(jobId: string, allowed: boolean): boolean {
	const job = scheduled.items.find((row) => row.id === jobId);
	if (job === undefined) return false;
	return request({ ...saveFromJob(job, job.paused), allow_skip_all: allowed });
}

/** TD-5586: let a listed job work freely, or have it ask. Keeps its pause. */
export function setJobChoice(jobId: string, choice: JobChoice): boolean {
	const job = scheduled.items.find((row) => row.id === jobId);
	if (job === undefined) return false;
	return request({ ...saveFromJob(job, job.paused), ...choiceFields(choice, job.origin) });
}

export function deleteScheduledJob(jobId: string): boolean {
	const job = scheduled.items.find((row) => row.id === jobId);
	if (job === undefined) return false;
	if (!request({ type: "delete_job", job_id: jobId })) return false;
	// The form was showing this row. Drop it now; a failed delete leaves
	// the row in the list and the user can open it again.
	if (scheduled.editingId === jobId) {
		savePending = false;
		formSent = false;
		scheduled.editingId = null;
		scheduled.templateId = "";
		scheduled.draft = freshDraft();
	}
	scheduled.deleted = [
		...scheduled.deleted.filter((row) => row.id !== jobId),
		{ id: jobId, name: job.instruction },
	];
	return true;
}

/** Undo a delete. The job comes back with its place and its history. */
export function restoreJob(jobId: string): boolean {
	return request({ type: "restore_job", job_id: jobId });
}

/** Take the "Deleted …" line away. The job stays deleted. */
export function dismissDeleted(jobId: string): void {
	scheduled.deleted = scheduled.deleted.filter((row) => row.id !== jobId);
}

/** End the turn a job is running. Its chat stays. */
export function stopJob(jobId: string): boolean {
	return request({ type: "stop_job", job_id: jobId });
}

/** Open or close one job's history. Opening asks for the log. */
export function toggleJobHistory(jobId: string): void {
	ensureStarted();
	const open = scheduled.historyOpen[jobId] !== true;
	scheduled.historyOpen = { ...scheduled.historyOpen, [jobId]: open };
	if (!open) return;
	const job = scheduled.items.find((row) => row.id === jobId);
	// Record the receipt we are fetching against before the reply, so a
	// job_list that still shows this last_run does not ask a second time.
	scheduled.historySeen = {
		...scheduled.historySeen,
		[jobId]: job?.last_run ?? null,
	};
	scheduled.historyMark = {
		...scheduled.historyMark,
		[jobId]: job === undefined ? null : receiptMark(job),
	};
	sendToDaemon({ type: "list_job_runs", job_id: jobId });
}

/** Ask the daemon to fire one job now. The schedule stays where it is. */
export function runJob(jobId: string): boolean {
	if (!scheduled.items.some((row) => row.id === jobId)) return false;
	return request({ type: "run_job", job_id: jobId });
}

/** Fill the draft from a template. Does not send `save_job`. */
export function applyTemplate(id: string): void {
	if (id === "") {
		scheduled.templateId = "";
		return;
	}
	const template = scheduled.templates.find((row) => row.id === id);
	if (template === undefined) {
		scheduled.templateId = "";
		return;
	}
	ensureStarted();
	templateFlags.awaitingSource = false;
	savePending = false;
	formSent = false;
	scheduled.editingId = null;
	clearErrors();
	scheduled.templateId = template.id;
	scheduled.draft = draftFromTemplate(template, scheduled.draft);
}

export function setTemplateName(value: string): void {
	scheduled.templateName = value;
	forgetError("name");
}

/** Store the current form under `templateName`. Does not create a job. */
export function saveAsTemplate(): boolean {
	const name = scheduled.templateName.trim();
	if (name === "") {
		refuseForm("name is required", { name: "name is required" });
		return false;
	}
	ensureStarted();
	clearErrors();
	const sent = sendToDaemon(saveTemplateFromDraft(name, scheduled.draft));
	if (sent) templateFlags.templateSavePending = true;
	return sent;
}

/**
 * Open Scheduled with this chat's workspace, pin, and first message.
 *
 * The pane stays put when the frame never leaves: there is nothing to fill.
 */
export function openScheduledFromSession(sessionId: string): boolean {
	ensureStarted();
	const sent = sendToDaemon({ type: "get_session_job_source", session_id: sessionId });
	if (!sent) return false;
	templateFlags.awaitingSource = true;
	savePending = false;
	formSent = false;
	scheduled.editingId = null;
	scheduled.templateId = "";
	clearErrors();
	scheduled.page = "form";
	showScheduled();
	return true;
}

function reduce(event: DaemonEventUnion): void {
	const templateSaved = templateFlags.templateSavePending;
	const templateOutcome = applyTemplateEvent(event, scheduled, templateFlags);
	if (templateOutcome.handled) {
		if (event.type === "error" && templateSaved) {
			claimInline(event);
			refuseForm(event.message, event.fields ?? {});
		}
		if (templateOutcome.clearJobSave) savePending = false;
		return;
	}
	if (event.type === "job_list") {
		scheduled.items = event.jobs;
		scheduled.unreadable = event.unreadable ?? 0;
		scheduled.restorable = event.restorable ?? [];
		scheduled.loading = false;
		// Only the line: a run that starts elsewhere also sends the list, and
		// must not take away the words beside a field being corrected.
		scheduled.error = null;
		syncOpenHistory(event.jobs);
		const created = event.jobs.some((row) => row.id === draftId);
		if (created) {
			draftId = newMessageId();
			// A row may have been opened, and saved, while the create was
			// under way: that form and its answer are the row's.
			if (scheduled.editingId === null) {
				formSent = false;
				scheduled.page = "list";
				scheduled.templateId = "";
				scheduled.draft = freshDraft();
			}
		}
		// A run that starts or ends sends the list too: only the one that
		// names the row answers its save. An older engine names none, and its
		// first list with a new job in it answers the create.
		if (savePending && (event.saved === undefined ? !created : event.saved === scheduled.editingId)) {
			savePending = false;
			formSent = false;
			scheduled.page = "list";
			scheduled.editingId = null;
			scheduled.templateId = "";
			scheduled.draft = freshDraft();
			return;
		}
		// The row being edited is gone (deleted elsewhere, or the ack raced
		// the click). The form must not keep offering Save for a missing id.
		if (
			scheduled.editingId !== null &&
			!event.jobs.some((row) => row.id === scheduled.editingId)
		) {
			savePending = false;
			formSent = false;
			scheduled.page = "list";
			scheduled.editingId = null;
			scheduled.draft = freshDraft();
		}
		return;
	}
	if (event.type === "job_runs") {
		if (!scheduled.items.some((row) => row.id === event.job_id)) return;
		scheduled.runs = { ...scheduled.runs, [event.job_id]: event.runs };
		return;
	}
	if (event.type === "job_draft") {
		scheduled.loading = false;
		if (!event.ok) {
			scheduled.error = event.detail ?? "could not parse job request";
			return;
		}
		clearErrors();
		scheduled.draft = {
			workspace: event.workspace ?? scheduled.draft.workspace,
			instruction: event.instruction ?? scheduled.draft.instruction,
			cadence: event.cadence ?? scheduled.draft.cadence,
			next_run: event.next_run ?? scheduled.draft.next_run,
			deliver_to: event.deliver_to ?? scheduled.draft.deliver_to,
			email_to: event.email_to ?? scheduled.draft.email_to,
			paused: event.paused ?? scheduled.draft.paused,
			// A sentence does not name a model, a lateness window, retries, a
			// follow-on, a calendar file, a max run time, or whether it asks.
			preset: scheduled.draft.preset,
			engine: scheduled.draft.engine,
			grace: scheduled.draft.grace,
			retries: scheduled.draft.retries,
			then: scheduled.draft.then,
			skip_calendar: scheduled.draft.skip_calendar,
			skip_match: scheduled.draft.skip_match,
			max_run: scheduled.draft.max_run,
			permissions: scheduled.draft.permissions,
		};
		return;
	}
	if (
		event.type === "error" &&
		!event.machine && // another computer's error is never this scheduler's (TD-5015)
		(event.code === "job_invalid" || event.code === "job_not_found" || event.code === "job_running")
	) {
		savePending = false;
		scheduled.loading = false;
		// Said in the form, so not again in a pop-up. A refused Pause or Run
		// now is not the form's, and keeps its pop-up: the line is out of sight.
		if (formSent && event.code === "job_invalid") {
			formSent = false;
			claimInline(event);
			refuseForm(event.message, event.fields ?? {});
		} else {
			scheduled.error = event.message;
		}
	}
}

/** Status plus summary. `last_run` does not move when a parked approval settles. */
function receiptMark(job: JobEntry): string {
	return `${job.last_status ?? ""}\u0000${job.last_summary ?? ""}`;
}

/** Keep open disclosures, and ask again when that job's receipt moved. */
function syncOpenHistory(jobs: JobEntry[]): void {
	const live = new Set(jobs.map((job) => job.id));
	const open: Record<string, boolean> = {};
	const seen: Record<string, string | null> = {};
	const marks: Record<string, string | null> = {};
	const runs: Record<string, JobRunEntry[]> = {};
	for (const [id, rows] of Object.entries(scheduled.runs)) {
		if (live.has(id)) runs[id] = rows;
	}
	for (const job of jobs) {
		if (scheduled.historyOpen[job.id] !== true) continue;
		open[job.id] = true;
		const current = job.last_run ?? null;
		const mark = receiptMark(job);
		const had = Object.prototype.hasOwnProperty.call(scheduled.historySeen, job.id);
		const runMoved = (scheduled.historySeen[job.id] ?? null) !== current;
		const markMoved = (scheduled.historyMark[job.id] ?? null) !== mark;
		if (had && (runMoved || markMoved)) {
			sendToDaemon({ type: "list_job_runs", job_id: job.id });
		}
		seen[job.id] = current;
		marks[job.id] = mark;
	}
	scheduled.historyOpen = open;
	scheduled.historySeen = seen;
	scheduled.historyMark = marks;
	scheduled.runs = runs;
}
