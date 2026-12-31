// Artifacts rail store (TD-3202).
//
// Bound-session list from `artifact_list` / `artifact_ready`. Click sends
// `open_artifact`; preview bytes come from a wall-limited reader, never
// `fetch()` of an arbitrary URL. Protocol path metadata is daemon truth;
// the UI does not invent a file tree.

import { onEvent, sendToDaemon } from "./connection-status.svelte.js";
import { projects } from "./projects.svelte.js";
import { claimInline } from "./inline-errors";
import { artifactPreviewKind, isSentFile, isWorkspaceArtifact, type ArtifactPreviewKind } from "./artifacts";
import { hostCommandError, readTextFileCommand } from "./host-read";
import { isBridged } from "./bridged-id";
import { isTauri } from "./open-file";
import type { Artifact, ArtifactEntry, DaemonEventUnion } from "./protocol";

export interface ArtifactPreview {
	artifactId: string;
	title: string;
	mime: string;
	path: string;
	kind: ArtifactPreviewKind;
	source: string | null;
	/** The artifact's file name when it has one (TD-5254). Text the agent
	 *  handed over lives at `artifacts/<id>`, which has no extension, so the
	 *  name is what picks the preview and the highlighting. */
	name: string | null;
	caption: string | null;
}

export const artifacts = $state({
	sessionId: null as string | null,
	workspacePath: null as string | null,
	items: [] as ArtifactEntry[],
	selectedId: null as string | null,
	preview: null as ArtifactPreview | null,
	loading: false,
	error: null as string | null,
});

export type ArtifactSourceReader = (args: {
	path: string;
	workspacePath: string | null;
	sessionId: string;
	artifactId: string;
}) => Promise<string>;

let sourceReader: ArtifactSourceReader = defaultSourceReader;
let started = false;
let previewToken = 0;
let stopEvents: (() => void) | null = null;

function ensureStarted(): void {
	if (started) return;
	started = true;
	stopEvents = onEvent(reduce);
}

export function setArtifactSourceReader(reader: ArtifactSourceReader | null): void {
	sourceReader = reader ?? defaultSourceReader;
}

export function startArtifacts(): () => void {
	ensureStarted();
	return () => {
		started = false;
		stopEvents?.();
		stopEvents = null;
	};
}

export function resetArtifacts(): void {
	started = false;
	stopEvents?.();
	stopEvents = null;
	previewToken += 1;
	artifacts.sessionId = null;
	artifacts.workspacePath = null;
	artifacts.items = [];
	artifacts.selectedId = null;
	artifacts.preview = null;
	artifacts.loading = false;
	artifacts.error = null;
	sourceReader = defaultSourceReader;
}

/** Bind the pane to a session and ask the daemon for its list. */
export function bindArtifacts(sessionId: string | null, workspacePath: string | null): void {
	ensureStarted();
	const same = sessionId === artifacts.sessionId;
	artifacts.sessionId = sessionId;
	artifacts.workspacePath = workspacePath;
	if (!same) {
		previewToken += 1;
		artifacts.items = [];
		artifacts.selectedId = null;
		artifacts.preview = null;
		artifacts.error = null;
		artifacts.loading = false;
	}
	// Another computer's artifacts are files on that computer, and previews
	// read this one's disk (TD-5015): the pane says so instead of asking.
	if (sessionId !== null && !isBridged(sessionId)) {
		sendToDaemon({ type: "list_artifacts", session_id: sessionId });
	}
}

export function selectArtifact(artifactId: string): boolean {
	const item = artifacts.items.find((row) => row.artifact_id === artifactId);
	if (item === undefined || artifacts.sessionId === null || isBridged(artifacts.sessionId)) return false;
	// A sent file is a card with its own buttons, never a preview (TD-5144).
	if (isSentFile(item)) return false;
	artifacts.selectedId = artifactId;
	artifacts.preview = null;
	artifacts.error = null;
	artifacts.loading = sendToDaemon({
		type: "open_artifact",
		session_id: artifacts.sessionId,
		artifact_id: artifactId,
	});
	return artifacts.loading;
}

/** Back to the list, where the list and the preview do not fit beside each other (TD-5567). */
export function closeArtifact(): void {
	previewToken += 1;
	artifacts.selectedId = null;
	artifacts.preview = null;
	artifacts.error = null;
	artifacts.loading = false;
}

function reduce(event: DaemonEventUnion): void {
	if ("session_id" in event && isBridged(event.session_id)) return;
	if (event.type === "artifact_list") {
		if (event.session_id !== artifacts.sessionId) return;
		artifacts.items = event.artifacts;
		if (
			artifacts.selectedId !== null &&
			!event.artifacts.some((row) => row.artifact_id === artifacts.selectedId)
		) {
			previewToken += 1;
			artifacts.selectedId = null;
			artifacts.preview = null;
			artifacts.loading = false;
		}
		return;
	}
	if (event.type === "artifact_ready") {
		if (event.session_id !== artifacts.sessionId) return;
		// The sent-file fields ride along (TD-5144): the pane's card needs them.
		upsert({
			artifact_id: event.artifact_id,
			title: event.title,
			mime: event.mime,
			path: event.path,
			kind: event.kind,
			name: event.name,
			size: event.size,
			sha256: event.sha256,
			caption: event.caption,
			tool_call_id: event.tool_call_id,
		});
		// TD-5254: the agent showed the open artifact again. Read it again,
		// so the pane is never a stale copy of what the row now names.
		if (event.artifact_id === artifacts.selectedId && !isSentFile(event)) {
			selectArtifact(event.artifact_id);
		}
		return;
	}
	if (event.type === "artifact") {
		if (event.session_id !== artifacts.sessionId) return;
		if (event.artifact_id !== artifacts.selectedId) return;
		if (isSentFile(event)) return;
		beginPreview(event);
		return;
	}
	if (event.type === "error" && event.code === "artifact_not_found") {
		if (event.session_id != null && event.session_id !== artifacts.sessionId) return;
		artifacts.loading = false;
		artifacts.error = event.message;
		if (projects.surface === "artifacts") claimInline(event);
	}
}

function upsert(entry: ArtifactEntry): void {
	const at = artifacts.items.findIndex((row) => row.artifact_id === entry.artifact_id);
	if (at === -1) {
		artifacts.items = [...artifacts.items, entry];
		return;
	}
	const next = artifacts.items.slice();
	next[at] = entry;
	artifacts.items = next;
}

function beginPreview(event: Artifact): void {
	const name = event.name ?? null;
	const kind = artifactPreviewKind(event.mime, name ?? event.path);
	artifacts.preview = {
		artifactId: event.artifact_id,
		title: event.title,
		mime: event.mime,
		path: event.path,
		kind,
		source: null,
		name,
		caption: event.caption ?? null,
	};
	const token = ++previewToken;
	const sessionId = artifacts.sessionId;
	if (sessionId === null) {
		artifacts.loading = false;
		artifacts.error = "No session is bound.";
		return;
	}
	void sourceReader({
		path: event.path,
		workspacePath: artifacts.workspacePath,
		sessionId,
		artifactId: event.artifact_id,
	}).then(
		(source) => {
			if (token !== previewToken) return;
			if (artifacts.preview === null || artifacts.preview.artifactId !== event.artifact_id) {
				return;
			}
			artifacts.preview = { ...artifacts.preview, source };
			artifacts.loading = false;
		},
		(err: unknown) => {
			if (token !== previewToken) return;
			artifacts.loading = false;
			artifacts.error = hostCommandError(err, "Could not read artifact.");
		},
	);
}

async function defaultSourceReader(args: {
	path: string;
	workspacePath: string | null;
	sessionId: string;
	artifactId: string;
}): Promise<string> {
	if (!isTauri()) {
		throw new Error("Artifact preview is available in the desktop app.");
	}
	const { invoke } = await import("@tauri-apps/api/core");
	const workspace = isWorkspaceArtifact(args.path, args.artifactId) ? args.workspacePath : null;
	const sessionId = workspace === null ? args.sessionId : null;
	return invoke<string>(
		"read_text_file",
		readTextFileCommand({ path: args.path, workspace, sessionId }),
	);
}
