// Project-home surface store (TD-2801).
//
// The rail's Home / Projects / Artifacts / Scheduled / Code rows are honest
// about which surface the window is showing. Selecting a project is a
// UI choice — it does not attach a session. New chat and a recent
// click do that.

import type { RailSurface } from "./rail";

export const projects = $state({
	/** The main pane: chat (home), the project list/home, artifacts, or scheduled. */
	surface: "home" as RailSurface,
	/** Workspace path of the open project home; null is the list. */
	selectedPath: null as string | null,
	/** On a narrow window: the list of chats is pulled out, over the page. */
	listOut: false,
});

/** The chat itself is what the person wants to see. */
export function showHome(): void {
	projects.surface = "home";
	projects.listOut = false;
}

/** Open the project list. Clears any selected home so Projects is the list. */
export function showProjects(): void {
	projects.surface = "projects";
	projects.selectedPath = null;
}

/** Open the bound session's artifact list (TD-3202). */
export function showArtifacts(): void {
	projects.surface = "artifacts";
}

/** Open the scheduled-job list (TD-3805). */
export function showScheduled(): void {
	projects.surface = "scheduled";
}

/** Open the Code feed: project cards and recent milestones (TD-5440). */
export function showCode(): void {
	projects.surface = "code";
}

/** Open one project's home. */
export function selectProject(path: string): void {
	projects.selectedPath = path;
	projects.surface = "projects";
}

/** The page of the project in *path* is on the screen. */
export function projectInView(path: string | null): boolean {
	return path !== null && projects.surface === "projects" && projects.selectedPath === path;
}

export function resetProjects(): void {
	projects.surface = "home";
	projects.listOut = false;
	projects.selectedPath = null;
}
