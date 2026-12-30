<script lang="ts">
	import { closeTopModal as closeTop } from '../modal';
	import { startFieldUndo } from '../field-undo';
	// Application shell: two-pane workspace layout using only design tokens.
	// Left = chat pane, right = activity pane. The title bar (TD-1006) and
	// connection banner (TD-1003) sit in the shell header so daemon/socket
	// state is visible at all times. The activity pane hosts the activity
	// timeline (TD-1005), fed live from the daemon event stream, the files
	// pane (TD-1705), the work diffs stack (TD-3203), the resolved-stack
	// panel (TD-1201), and the usage and cost pane (TD-1706) behind an
	// Activity | Files | Work | Stack | Usage tab strip.
	// Failure notices (TD-1008) render as banners under the header (blocking)
	// or toasts bottom-right (transient); the footer hosts pending approval
	// cards (TD-1007) and memory proposals (TD-2402).
	import { onMount } from 'svelte';
	import SplitPane from './SplitPane.svelte';
	import SessionRail from './SessionRail.svelte';
	import ConnectionBanner from '../ConnectionBanner.svelte';
	import ActivityTimeline from './ActivityTimeline.svelte';
	import FilesPanel from './FilesPanel.svelte';
	import WorkPanel from './WorkPanel.svelte';
	import StackPanel from './StackPanel.svelte';
	import HooksPanel from './HooksPanel.svelte';
	import UsagePanel from './UsagePanel.svelte';
	import ScreenPane from './ScreenPane.svelte';
	import PreviewPane from './PreviewPane.svelte';
	import BrowserPane from './BrowserPane.svelte';
	import PlanPane from './PlanPane.svelte';
	import ApprovalBar from './ApprovalBar.svelte';
	import ApprovalWaitingNotice from './ApprovalWaitingNotice.svelte';
	import SafeStartNotice from './SafeStartNotice.svelte';
	import { restartSafely } from '../safe-start.svelte.js';
	import QuestionBar from './QuestionBar.svelte';
	import PlanReviewBar from './PlanReviewBar.svelte';
	import HeldAsksBar from './HeldAsksBar.svelte';
	import ScheduleProposalBar from './ScheduleProposalBar.svelte';
	import SteeringProposalBar from './SteeringProposalBar.svelte';
	import MemoryProposalBar from './MemoryProposalBar.svelte';
	import WorkspaceTrustCard from './WorkspaceTrustCard.svelte';
	import { onEvent } from '../connection-status.svelte.js';
	import { entries, push } from '../timeline-store.svelte.js';
	import { inspectorCounts, tabCount } from '../inspector';
	import {
		closeRowMenus,
		newSession,
		selectRow,
		sessions,
		setPickForNewSession,
		toggleCollapsed,
		visibleRows,
	} from '../sessions.svelte.js';
	import ChatPane from './chat/ChatPane.svelte';
	import ProjectPane from './ProjectPane.svelte';
	import ArtifactPane from './ArtifactPane.svelte';
	import ScheduledPane from './ScheduledPane.svelte';
	import CodePane from './CodePane.svelte';
	import { projects, showHome } from '../projects.svelte.js';
	import { startArtifacts, bindArtifacts } from '../artifacts.svelte.js';
	import { startScheduled, refreshJobs } from '../scheduled.svelte.js';
	import { startCodeFeed, refreshCodeFeed } from '../code-feed.svelte.js';
	import TitleBar from './TitleBar.svelte';
	import FootLine from './FootLine.svelte';
	import HeaderMore from './HeaderMore.svelte';
	import NotificationBanner from '../NotificationBanner.svelte';
	import UpdateBanner from '../UpdateBanner.svelte';
	import AutostartQuestion from './AutostartQuestion.svelte';
	import { startAutostart } from '../autostart.svelte';
	import { startUpdates, update } from '../update.svelte';
	import { bannerVisible } from '../update-status';
	import ToastStack from '../ToastStack.svelte';
	import WizardPane from './WizardPane.svelte';
	import DoctorPane from './DoctorPane.svelte';
	import DecisionsPane from './DecisionsPane.svelte';
	import RestoreFilesDialog from './RestoreFilesDialog.svelte';
	import TurnChangesDialog from './TurnChangesDialog.svelte';
	import SettingsPane from './SettingsPane.svelte';
	import CuPermissionsPane from './CuPermissionsPane.svelte';
	import CommandPalette from './CommandPalette.svelte';
	import Icon from './Icon.svelte';
	import { start as startOnboarding, onboarding, closeWizard } from '../onboarding.svelte.js';
	import { startSettings, openSettings, closeSettings, settings } from '../settings.svelte.js';
	import {
		startCuPermissions,
		closeCuPermissions,
		cuPermissions,
	} from '../cu-permissions.svelte.js';
	import { startDoctor, runDoctor, closeDoctor, doctor } from '../doctor.svelte.js';
	import { startDecisions, openDecisions, closeDecisions, decisions } from '../decisions.svelte.js';
	import { rewind, startRewind } from '../rewind-store.svelte.js';
	import { changes, startJobResults } from '../job-result-store.svelte.js';
	import { palette, openPalette, closePalette } from '../palette-store.svelte.js';
	import { rightPane, setRightPaneOpen, showRightPane, toggleRightPane, type RightPaneTab } from '../right-pane.svelte.js';
	import { startUsage, refreshUsage, usage } from '../usage.svelte.js';
	import { startStack, refreshStack } from '../stack-store.svelte.js';
	import { startHooks, refreshHooks } from '../hooks-store.svelte.js';
	import { startScreen, screen } from '../screen.svelte.js';
	import { startCuIndicators } from '../screen-indicator.svelte.js';
	import { startDesign, toggleDesign } from '../design.svelte.js';
	import { screenTabVisible } from '../screen';
	import { startOsNotify, createTauriOsNotifyBridge } from '../os-notify.svelte.js';
	import { startCuFocus } from '../cu-focus.svelte.js';
	import { startCloseHint } from '../close-hint';
	import { startQuickEntryPermission } from '../quick-entry-permission';
	import { startCoworkerIndicator } from '../coworker-indicator.svelte.js';
	import { isTauri } from '../open-file';
	import { pickFolder } from '../pick-folder';
	import { localWorkspacePath, session } from '../session-status.svelte.js';
	import { startCuKill, engageFromShortcut } from '../cu-kill.svelte.js';
	import { startGrok } from '../grok.svelte.js';
	import { startTaskLists } from '../task-list-store.svelte.js';
	import { startShellJobs } from '../shell-jobs-store.svelte.js';
	import { startWorkers } from '../workers-store.svelte.js';
	import { startGoals } from '../goal-store.svelte.js';
	import { startBrowserPanel, tabIdFor } from '../browser-panel.svelte.js';
	import { startAlertTaps } from '../alert-chat.svelte.js';
	import { startVoice } from '../voice.svelte.js';
	import { readAloud, startReadAloud, stopReadAloud } from '../read-aloud.svelte.js';
	import { modelSlot, resolveShortcut, sessionSlot, swallowEscapeRepeats } from '../shortcuts';
	import { pickSlot } from '../model-pick';
	import { sessionIdAtSlot, stepSessionId } from '../rail';
	import { sessionOrderAcross } from '../machines';
	import { machines } from '../machines.svelte.js';
	import { chat, cancelTurn } from '../chat-store.svelte.js';
	import { showCancel } from '../chat-store';
	import { workspaces, closeWorkspaceMenu } from '../workspaces.svelte.js';
	import ReadAloudStop from './ReadAloudStop.svelte';
	import RemoteConnectForm from './RemoteConnectForm.svelte';
	import { installBack, isBackPress, pageStep } from '../back';
	import { narrowMediaQuery } from '../layout-mode';
	import { states } from '../looks/parts';
	import { look } from '../looks/store.svelte.js';
	import { rowTitleFull } from '../rail-activity';

	// TD-3701: one AppShell. Below 640px the CSS hides rail + inspector;
	// projects.listOut / rightPane.open reveal them again. The inspector starts
	// collapsed on desktop too so the chat pane stays uncluttered until opened.
	let narrow = $state(false);

	// Retro (TD-5567): a window of that time has the name of what is open in its
	// title bar. The other looks have no title bar to put it in. Drawn by the
	// sheet from `data-name`: it repeats what the list says, so nobody has to
	// hear it twice.
	const openName = $derived.by(() => {
		if (look.current !== 'retro') return null;
		if (projects.surface !== 'home') return projects.surface[0].toUpperCase() + projects.surface.slice(1);
		const row = sessions.rows.find((one) => one.sessionId === chat.sessionId);
		return row === undefined ? null : rowTitleFull(row);
	});

	// TD-5171: on a phone one panel shows at a time, full width. The list
	// opens expanded, and picking a session or a surface goes back to it.
	function toggleRail(): void {
		projects.listOut = !projects.listOut;
		if (!projects.listOut) return;
		setRightPaneOpen(false);
		if (sessions.collapsed) toggleCollapsed();
	}

	/** The list was asked to go, or did what it was opened for. */
	function closeRail(): void {
		projects.listOut = false;
	}

	function toggleInspector(): void {
		toggleRightPane();
		if (narrow && rightPane.open) projects.listOut = false;
	}

	$effect(() => {
		void session.sessionId;
		void projects.surface;
		projects.listOut = false;
	});

	// Global shortcuts (TD-1609): Esc peels layers (menu → palette → modal →
	// turn), ⌘, opens settings (TD-1703), ⌘K the command palette (TD-1707).
	// The mapping itself is pure — see shortcuts.ts. One listener, one layer
	// order: no pane installs a keydown handler of its own.
	function onGlobalKeydown(event: KeyboardEvent): void {
		const action = resolveShortcut(
			{
				key: event.key,
				repeat: event.repeat,
				defaultPrevented: event.defaultPrevented,
				metaKey: event.metaKey,
				ctrlKey: event.ctrlKey,
				shiftKey: event.shiftKey,
				altKey: event.altKey,
				code: event.code,
				altGraph: event.getModifierState?.('AltGraph') === true,
			},
			{
				workspaceMenuOpen: workspaces.menuOpen,
				paletteOpen: palette.open,
				modalOpen:
					onboarding.open ||
					doctor.open ||
					decisions.open ||
					settings.open ||
					cuPermissions.open ||
					rewind.phase !== 'closed' ||
					changes.open ||
					palette.open,
				turnLive: showCancel(chat.turnState),
				rowMenuOpen:
					sessions.menuFor !== null ||
					sessions.confirmDeleteFor !== null ||
					sessions.moveFor !== null ||
					sessions.renameFor !== null ||
					sessions.closeWorktreeFor !== null,
				moreOpen,
				composerFocused:
					!isBackPress(event) &&
					document.activeElement instanceof Element &&
					document.activeElement.closest('.composer') !== null,
				// The phone's Back comes as an Escape too, and goes back.
				readingAloud: !isBackPress(event) && readAloud.messageId !== null,
			},
		);
		if (action === null) return;
		event.preventDefault();
		if (action === 'close-menu') closeWorkspaceMenu();
		// A modal opened over the palette (⌘, from it) closes first (round 3).
		else if (action === 'close-palette') {
			if (!closeTop()) closePalette();
		}
		else if (action === 'close-modal') closeTopModal();
		else if (action === 'close-row-menu') closeRowMenus();
		else if (action === 'close-more') moreOpen = false;
		else if (action === 'cancel-turn') cancelTurn();
		else if (action === 'stop-reading') stopReadAloud();
		else if (action === 'open-palette') openPalette();
		else if (action === 'toggle-design') {
			if (toggleDesign()) showRightPane('screen');
		} else if (action === 'stop-computer-use') engageFromShortcut();
		else if (action === 'safe-restart') restartSafely();
		else if (action === 'new-session') newSession();
		else if (action === 'next-session' || action === 'prev-session') {
			const id = stepSessionId(sessionOrder(), chat.sessionId, action === 'next-session' ? 1 : -1);
			if (id !== null) selectRow(id);
		} else if (action === 'pick-session') {
			const slot = sessionSlot({
				key: event.key,
				metaKey: event.metaKey,
				ctrlKey: event.ctrlKey,
				shiftKey: event.shiftKey,
				altKey: event.altKey,
			});
			const id = slot === null ? null : sessionIdAtSlot(sessionOrder(), slot);
			if (id !== null) selectRow(id);
		} else if (action === 'pick-model') {
			// TD-5236: the same as a click on that model's row in the picker.
			const slot = modelSlot({
				key: event.key,
				code: event.code,
				metaKey: event.metaKey,
				ctrlKey: event.ctrlKey,
				shiftKey: event.shiftKey,
				altKey: event.altKey,
				altGraph: event.getModifierState?.('AltGraph') === true,
			});
			if (slot !== null) pickSlot(slot);
		} else openSettings();
	}

	// The rail's rows in the order it draws them (navigation round, 2026-09):
	// what ⌘⌥↑ / ⌘⌥↓ step through and what ⌘1…⌘9 index into. Read at the
	// keypress rather than derived, so the shell keeps no copy of the rail.
	// TD-5015: with other computers paired it walks each computer's block
	// in turn; with none it is the single list's order, unchanged.
	function sessionOrder(): string[] {
		return sessionOrderAcross(visibleRows(), machines.list);
	}

	// Top-most first, matching DOM order at the same --z-modal (settings is
	// last among the panes, so it paints above decisions/doctor/wizard).
	function closeTopModal(): void {
		// The modal on top closes, whatever order they opened in (TD-5405).
		if (closeTop()) return;
		if (cuPermissions.open) closeCuPermissions();
		else if (settings.open) closeSettings();
		else if (decisions.open) closeDecisions();
		else if (doctor.open) closeDoctor();
		else if (onboarding.open) closeWizard();
	}

	// Feed every daemon event into the timeline for the lifetime of the shell,
	// and start first-run detection (TD-1101) — the wizard probes setup state
	// after each handshake and opens when no API key is stored. The doctor
	// subscription (TD-1104) listens for diagnostics reports; the decisions
	// store (TD-1202) collects decision_logged events for its panel.
	onMount(() => {
		const offTimeline = onEvent(push);
		const offWizard = startOnboarding();
		const offDoctor = startDoctor();
		const offDecisions = startDecisions();
		const offRewind = startRewind();
		const offResults = startJobResults();
		const offSettings = startSettings();
		const offCuPerms = startCuPermissions();
		const offUsage = startUsage();
		// TD-4825: a "+" press with no sessions to anchor on opens the
		// workspace picker instead of doing nothing.
		setPickForNewSession(pickFolder);
		// TD-1204: subscribe for the window's life, not the tab's. The
		// panel is only mounted on Stack; a reply with no subscriber is
		// dropped and the pane stays on "No instruction stack yet."
		const offStack = startStack();
		const offHooks = startHooks();
		const offOsNotify = startOsNotify(isTauri() ? createTauriOsNotifyBridge() : undefined);
		const offCuFocus = startCuFocus();
		const offArtifacts = startArtifacts();
		const offScheduled = startScheduled();
		const offCodeFeed = startCodeFeed();
		const offScreen = startScreen();
		const offCuIndicators = startCuIndicators();
		const offDesign = startDesign();
		const offCoworker = startCoworkerIndicator();
		const offCuKill = startCuKill();
		const offGrok = startGrok();
		const offTaskLists = startTaskLists();
		const offShellJobs = startShellJobs();
		const offWorkers = startWorkers();
		const offGoals = startGoals();
		const offVoice = startVoice();
		const offReadAloud = startReadAloud();
		// TD-5471: the model opening this chat's page brings up Browser.
		const offBrowser = startBrowserPanel({
			currentTab: () => tabIdFor(chat.sessionId),
			openPane: () => showRightPane('browser'),
		});
		let offUpdates = () => {};
		void startUpdates().then((off) => {
			offUpdates = off;
		});
		let offAutostart = () => {};
		void startAutostart().then((off) => {
			offAutostart = off;
		});
		const offEscapeRepeats = swallowEscapeRepeats();
		let offFieldUndo = () => {};
		void startFieldUndo().then((off) => {
			offFieldUndo = off;
		});
		let offCloseHint = () => {};
		void startCloseHint().then((off) => {
			offCloseHint = off;
		});
		let offQuickEntryPermission = () => {};
		void startQuickEntryPermission().then((off) => {
			offQuickEntryPermission = off;
		});
		// TD-5535: what Android's Back closes once no dialog or menu is open.
		const offBack = installBack([
			{ open: () => narrow && rightPane.open, close: () => setRightPaneOpen(false) },
			{ open: () => narrow && projects.listOut, close: () => (projects.listOut = false) },
			pageStep,
			{ open: () => projects.surface !== 'home', close: showHome },
		]);
		// TD-5599: a tapped alert on the phone opens its chat.
		const offAlertTaps = startAlertTaps();
		const mq = window.matchMedia(narrowMediaQuery());
		let restoreRightPane = false;
		const syncNarrow = () => {
			const next = mq.matches;
			if (next !== narrow) {
				narrow = next;
				projects.listOut = false;
				if (next) {
					restoreRightPane = rightPane.open;
					setRightPaneOpen(false);
				} else if (restoreRightPane) {
					setRightPaneOpen(true);
					restoreRightPane = false;
				}
			}
		};
		syncNarrow();
		mq.addEventListener('change', syncNarrow);
		return () => {
			offTimeline();
			offWizard();
			offDoctor();
			offDecisions();
			offRewind();
			offResults();
			offSettings();
			offCuPerms();
			offUsage();
			offStack();
			offHooks();
			offOsNotify();
			offCuFocus();
			offArtifacts();
			offScheduled();
			offCodeFeed();
			offScreen();
			offCuIndicators();
			offDesign();
			offCoworker();
			offCuKill();
			offGrok();
			offTaskLists();
			offShellJobs();
			offWorkers();
			offGoals();
			offVoice();
			offReadAloud();
			offBrowser();
			offUpdates();
			offEscapeRepeats();
			offFieldUndo();
			offCloseHint();
			offQuickEntryPermission();
			offBack();
			offAlertTaps();
			mq.removeEventListener('change', syncNarrow);
		};
	});

	// Refresh when Stack is the visible tab and when the bound session
	// changes under it. Palette "Stack" and the tab button both go
	// through `showRightPane`, so one effect covers both.
	$effect(() => {
		if (rightPane.tab !== 'stack') return;
		void session.sessionId;
		refreshStack();
	});

	// Hooks (TD-5134): refreshed the same way; live runs arrive as events.
	$effect(() => {
		if (rightPane.tab !== 'hooks') return;
		void session.sessionId;
		refreshHooks();
	});

	$effect(() => {
		if (projects.surface !== 'artifacts') return;
		// A worktree session's files are in its worktree (TD-5126).
		const tree = sessions.rows.find((r) => r.sessionId === session.sessionId)?.worktree;
		bindArtifacts(session.sessionId, tree?.path ?? session.workspacePath);
	});

	// Code (TD-5440): asked once when opened; after that the daemon pushes.
	$effect(() => {
		if (projects.surface !== 'code') return;
		refreshCodeFeed();
	});

	$effect(() => {
		if (projects.surface !== 'scheduled') return;
		// The scheduler is this computer's: a remote session's path never
		// prefills a job here (TD-5015).
		refreshJobs(localWorkspacePath());
	});

	// The usage pane (TD-1706) reads the audit store, which the live event
	// stream does not update — so it loads when the tab is first opened
	// rather than polling behind a tab nobody is looking at.
	function showUsage(): void {
		showRightPane('usage');
		if (!usage.loaded) refreshUsage();
	}

	let showScreenTab = $derived(
		screenTabVisible({
			boundSessionId: screen.boundSessionId,
			sessionId: session.sessionId,
			hasFrame: screen.hasFrame,
			hasCuTool: screen.hasCuTool,
		}),
	);

	// First computer-use turn in a session opens Screen so the glow and
	// frame are watchable. Later tab changes are the user's.
	let openedScreenFor = $state<string | null>(null);
	$effect(() => {
		const id = session.sessionId;
		if (id === null) {
			openedScreenFor = null;
			return;
		}
		if (showScreenTab && openedScreenFor !== id) {
			openedScreenFor = id;
			showRightPane('screen');
		}
	});

	// The tabs you reach for every turn stay on the strip, Browser among them
	// since the model drives it (TD-5471); the rest wait under More. Eight
	// tabs at the same weight was a row nobody could scan.
	// When a More view is showing, the More button takes that view's name.
	const PRIMARY_TABS: readonly (readonly [RightPaneTab, string])[] = [
		['activity', 'Activity'],
		['files', 'Files'],
		['work', 'Work'],
		['browser', 'Browser'],
	];
	let moreTabs = $derived<(readonly [RightPaneTab, string])[]>([
		['stack', 'Stack'],
		['usage', 'Usage'],
		...(showScreenTab ? ([['screen', 'Screen']] as const) : []),
		['preview', 'Preview'],
		['plan', 'Plan'],
		['hooks', 'Hooks'],
	]);
	let moreOpen = $state(false);
	let moreRoot: HTMLElement | undefined = $state();
	let activeMore = $derived(moreTabs.find(([id]) => id === rightPane.tab) ?? null);

	// Files and Work carry their counts on the strip, from the same fold the
	// panes render from, so "did the agent write anything?" needs no click.
	let counts = $derived(inspectorCounts(entries));

	function badgeFor(id: RightPaneTab): string | null {
		if (id === 'files') return tabCount(counts.files);
		if (id === 'work') return tabCount(counts.work);
		return null;
	}

	function pickTab(id: RightPaneTab): void {
		moreOpen = false;
		if (id === 'usage') showUsage();
		else showRightPane(id);
	}

	function onWindowClick(event: MouseEvent): void {
		if (!moreOpen) return;
		if (moreRoot !== undefined && event.target instanceof Node && moreRoot.contains(event.target)) {
			return;
		}
		moreOpen = false;
	}

	function onMoreKeydown(event: KeyboardEvent): void {
		if (event.key !== 'Escape' || !moreOpen) return;
		// The menu is the layer to peel; the global Esc must not also cancel
		// a live turn underneath it.
		event.preventDefault();
		event.stopPropagation();
		moreOpen = false;
	}
</script>

<svelte:window onkeydown={onGlobalKeydown} onclick={onWindowClick} />

{#snippet sessionsButton()}
	<button
		class="shell-gear"
		data-part="header-sessions header-button icon-button"
		type="button"
		title="Sessions"
		aria-label="Show sessions"
		aria-pressed={projects.listOut}
		data-state={projects.listOut ? 'on' : undefined}
		onclick={toggleRail}><Icon name="panel-left" size={16} /></button
	>
{/snippet}

<header class="shell-header" data-part="header">
	<span class="shell-title" data-part="header-title">TST Desk</span>
	<!-- Modern (TD-5567) has it at the left edge, before the chat's name. -->
	{#if narrow && look.current === 'modern'}{@render sessionsButton()}{/if}
	{#if openName !== null}<span class="shell-open" data-part="header-open" data-name={openName}></span>{/if}
	<!-- Connection state (TD-1003) sits beside the wordmark: nothing at all
	     while connected, a labelled pill for anything else. -->
	<ConnectionBanner />
	<TitleBar />
	<SafeStartNotice />
	<span class="shell-spacer" data-part="header-spacer"></span>
	<!-- Command palette (TD-1707) — also ⌘K. The title is how the shortcut is
	     discovered, the same way the gear announces ⌘, (TD-1609). -->
	<button
		class="shell-gear"
		data-part="header-search header-button icon-button"
		type="button"
		title="Commands (⌘K)"
		aria-label="Open command palette"
		onclick={openPalette}><Icon name="search" size={16} /></button
	>
	{#if narrow && look.current === 'modern'}
		<!-- One button for both, so the chat's name has the room (TD-5567). -->
		<HeaderMore
			entries={[
				{ label: 'Decisions', icon: 'scroll', run: openDecisions },
				{ label: 'Doctor', icon: 'stethoscope', run: runDoctor },
			]}
		/>
	{:else}
		<!-- Review the session's decisions (TD-1202) at any time. -->
		<button
			class="shell-gear"
			data-part="header-decisions header-button icon-button"
			type="button"
			title="Decisions"
			aria-label="Open decisions ledger"
			onclick={openDecisions}><Icon name="scroll" size={16} /></button
		>
		<!-- Run the doctor (TD-1104) at any time. -->
		<button
			class="shell-gear"
			data-part="header-doctor header-button icon-button"
			type="button"
			title="Doctor"
			aria-label="Run doctor diagnostics"
			onclick={runDoctor}><Icon name="stethoscope" size={16} /></button
		>
	{/if}
	{#if narrow && look.current !== 'modern'}{@render sessionsButton()}{/if}
	<button
		class="shell-gear"
		data-part="header-side header-button icon-button"
		type="button"
		title={rightPane.open ? 'Hide activity pane' : 'Show activity pane'}
		aria-label={rightPane.open ? 'Hide activity pane' : 'Show activity pane'}
		aria-pressed={rightPane.open}
		data-state={rightPane.open ? 'on' : undefined}
		onclick={toggleInspector}><Icon name="panel-right" size={16} /></button
	>
	<!-- Settings is reached from the rail's account anchor (TD-1712) or ⌘,;
	     the header no longer buries it behind a gear. -->
</header>

<NotificationBanner />
{#if bannerVisible(update.status, update.dismissed)}
	<UpdateBanner />
{:else}
	<AutostartQuestion />
{/if}

<div
	class="shell-body"
	data-part="shell-body"
	class:shell-show-rail={projects.listOut}
	class:shell-show-inspector={narrow && rightPane.open}
	class:shell-hide-inspector={!narrow && !rightPane.open}
	data-state={states({ 'rail-over': projects.listOut, 'side-over': narrow && rightPane.open, 'side-hidden': !narrow && !rightPane.open })}
>
	<!-- Session rail (TD-1701): collapsible session list at the left edge. -->
	<SessionRail onclose={narrow ? closeRail : undefined} />
	<SplitPane>
		{#snippet left()}
			<section
				class="pane-chat"
				data-part="main"
				aria-label={projects.surface === 'projects'
					? 'Projects'
					: projects.surface === 'artifacts'
						? 'Artifacts'
						: projects.surface === 'scheduled'
							? 'Scheduled'
							: projects.surface === 'code'
								? 'Code'
								: 'Chat pane'}
			>
				<!-- Chat stays mounted when another surface is showing so the
				     store subscription is not torn down (TD-2801). -->
				<div
					class="pane-layer"
					data-part="main-layer"
					class:pane-hidden={projects.surface !== 'home'}
					data-state={projects.surface !== 'home' ? 'hidden' : undefined}
					aria-hidden={projects.surface !== 'home'}
				>
					<ChatPane />
				</div>
				{#if projects.surface === 'projects'}
					<div class="pane-layer" data-part="main-layer"><ProjectPane /></div>
				{:else if projects.surface === 'artifacts'}
					<div class="pane-layer" data-part="main-layer"><ArtifactPane /></div>
				{:else if projects.surface === 'scheduled'}
					<div class="pane-layer" data-part="main-layer"><ScheduledPane /></div>
				{:else if projects.surface === 'code'}
					<div class="pane-layer" data-part="main-layer"><CodePane /></div>
				{/if}
			</section>
		{/snippet}
		{#snippet right()}
			<section class="pane-activity" data-part="side" aria-label="Activity, files, work, browser, stack, usage, and screen pane">
				<div class="pane-tabs" data-part="side-tabs tabs" role="tablist" aria-label="Right pane views">
					<!-- Activity (TD-1005), Files (TD-1705: the same event stream,
					     folded by path), Work (TD-3203). -->
					{#each PRIMARY_TABS as [id, label] (id)}
						{@const badge = badgeFor(id)}
						<button
							role="tab"
							type="button"
							aria-selected={rightPane.tab === id}
							class="tab"
							data-part="side-tab tab"
							class:tab-active={rightPane.tab === id}
							data-state={rightPane.tab === id ? 'active' : undefined}
							onclick={() => pickTab(id)}
						>
							{label}
							{#if badge !== null}
								<span class="tab-count" data-part="side-tab-count badge">{badge}</span>
							{/if}
						</button>
					{/each}
					<!-- Stack (TD-1201), Usage (TD-1706: the audit store's rollups
					     and exports), Screen, Preview and Plan wait under More. -->
					<!-- svelte-ignore a11y_no_static_element_interactions -->
					<div class="more" data-part="side-more" bind:this={moreRoot} onkeydown={onMoreKeydown}>
						<button
							class="tab tab-more"
							data-part="side-tab-more tab"
							class:tab-active={activeMore !== null}
							data-state={activeMore !== null ? 'active' : undefined}
							type="button"
							aria-haspopup="menu"
							aria-expanded={moreOpen}
							onclick={() => (moreOpen = !moreOpen)}
						>
							{activeMore === null ? 'More' : activeMore[1]}
							<span class="tab-caret" data-part="side-tab-caret" aria-hidden="true"><Icon name="chevron-down" size={12} /></span>
						</button>
						{#if moreOpen}
							<div class="more-menu" data-part="side-menu menu" role="menu" aria-label="More views">
								{#each moreTabs as [id, label] (id)}
									<button
										class="more-item"
										data-part="side-menu-item menu-item"
										class:more-item-active={rightPane.tab === id}
										data-state={rightPane.tab === id ? 'active' : undefined}
										role="menuitemradio"
										aria-checked={rightPane.tab === id}
										type="button"
										onclick={() => pickTab(id)}
									>
										{label}
									</button>
								{/each}
							</div>
						{/if}
					</div>
				</div>
				{#if rightPane.tab === 'activity'}
					<!-- SHELL-03: a render failure stays in this pane; toasts and the chat carry on. -->
					<svelte:boundary>
						<ActivityTimeline />
						{#snippet failed(_error, reset)}
							<p class="pane-failed" data-part="side-failed">
								Activity couldn't show this chat's events.
								<button data-part="button" type="button" onclick={reset}>Try again</button>
							</p>
						{/snippet}
					</svelte:boundary>
				{:else if rightPane.tab === 'files'}
					<FilesPanel />
				{:else if rightPane.tab === 'work'}
					<WorkPanel />
				{:else if rightPane.tab === 'browser'}
					<BrowserPane sessionId={chat.sessionId} />
				{:else if rightPane.tab === 'usage'}
					<UsagePanel />
				{:else if rightPane.tab === 'screen'}
					<ScreenPane />
				{:else if rightPane.tab === 'preview'}
					<PreviewPane />
				{:else if rightPane.tab === 'plan'}
					<PlanPane />
				{:else if rightPane.tab === 'hooks'}
					<HooksPanel />
				{:else}
					<StackPanel />
				{/if}
			</section>
		{/snippet}
	</SplitPane>
</div>

<ApprovalBar />
<ApprovalWaitingNotice />
<QuestionBar />
<PlanReviewBar />
<HeldAsksBar />
<SteeringProposalBar />
<ScheduleProposalBar />
<WorkspaceTrustCard />
{#if projects.surface === 'home'}
	<MemoryProposalBar />
{/if}
{#if look.current === 'modern'}
	<!-- The folder and the facts, last as on the screen (TD-5567). -->
	<FootLine />
{/if}
<ToastStack />
<WizardPane />
<DoctorPane />
<DecisionsPane />
<RestoreFilesDialog />
<TurnChangesDialog />
<SettingsPane />
<CuPermissionsPane />
<CommandPalette />
<RemoteConnectForm />
<!-- Last: Tab reaches it after the open dialog's own controls. -->
<ReadAloudStop overDialog />

<style>
	.pane-failed {
		padding: var(--space-4) var(--space-6);
		color: var(--color-ink-secondary);
	}

	.shell-header {
		display: flex;
		align-items: center;
		gap: var(--space-4);
		height: var(--header-height);
		padding: 0 var(--header-pad);
		border-bottom: var(--header-line);
		background: var(--header-bg);
		flex-shrink: 0;
	}

	.shell-title {
		white-space: nowrap;
		font-family: var(--font-display);
		font-size: var(--text-base);
		font-weight: var(--weight-display);
		letter-spacing: var(--tracking-display);
		color: var(--color-ink);
	}

	/* Only in the Retro look, which says where it shows (looks/retro.css). */
	.shell-open {
		display: none;
	}

	/* Push the header's tool buttons to the right edge. */
	.shell-spacer {
		flex: 1;
	}

	/* Header affordances: palette (TD-1707), decisions (TD-1202), doctor
	   (TD-1104), and the narrow-viewport rail/inspector toggles (TD-3701). */
	.shell-gear {
		display: inline-flex;
		align-items: center;
		border: none;
		background: transparent;
		font-size: var(--text-base);
		color: var(--color-ink-secondary);
		cursor: pointer;
		padding: var(--space-1) var(--space-2);
		border-radius: var(--radius-md);
		line-height: 1;
	}

	.shell-gear:hover {
		background: var(--color-sunken);
		color: var(--color-ink);
	}

	.shell-gear[aria-pressed='true'] {
		color: var(--color-active-ink);
	}

	.shell-body {
		flex: 1;
		min-height: 0;
		display: flex;
	}

	/* In Classic every card that waits is open, and together they ask for more
	   than the window has: the message box with Stop keeps its place. */
	:global(:root[data-look='classic']) .shell-body:has(~ :global([data-part~='bar'])) {
		min-height: calc(128 / 24 * 1lh);
	}

	/* The list beside it scrolls as a whole then, and does not lie on the cards. */
	:global(:root[data-look='classic']) .shell-body:has(~ :global([data-part~='bar'])) > :global([data-part~='rail']) {
		overflow: hidden auto;
	}

	:global(:root[data-look='classic']) .shell-body:has(~ :global([data-part~='bar'])) :global([data-part~='rail-list']) {
		min-height: 6rem;
	}

	/* The split pane shares the flex line with the rail (TD-1701): grow into
	   what the rail leaves, never push past it. */
	.shell-body > :global(.splitpane) {
		flex: 1;
		min-width: 0;
	}

	.pane-chat,
	.pane-activity {
		height: 100%;
		color: var(--color-ink);
		/* The window background (TD-5202) is fixed at z-index -1, under this
		   shell and above the page ground. A solid fill on either column
		   hides it. */
		background: transparent;
	}

	.pane-layer {
		height: 100%;
		min-height: 0;
	}

	.pane-hidden {
		display: none;
	}

	.pane-activity {
		display: flex;
		flex-direction: column;
	}

	/* Where the pane is too narrow for one row of them there are two. */
	.pane-tabs {
		display: flex;
		flex-wrap: wrap;
		align-items: flex-end;
		gap: var(--space-1);
		padding: var(--space-2) var(--space-4) 0;
		border-bottom: var(--border-width) solid var(--color-hairline);
		flex-shrink: 0;
	}

	.tab {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		padding: var(--space-1) var(--space-3);
		border: none;
		border-bottom: var(--tab-mark) solid transparent;
		background: none;
		color: var(--color-ink-muted);
		font-size: var(--text-sm);
		cursor: pointer;
		transition: color var(--transition-fast);
	}

	.tab:hover {
		color: var(--color-ink);
	}

	.tab:focus-visible {
		outline-offset: -2px;
		border-radius: var(--radius-sm);
	}

	.tab-active {
		color: var(--color-ink);
		font-weight: var(--weight-semibold);
		border-bottom-color: var(--color-active-mark);
	}

	.tab-caret {
		display: inline-flex;
		color: var(--color-ink-muted);
	}

	/* Count pill: quiet enough to sit on an inactive tab, readable on the
	   active one. Tabular digits keep 9 → 10 from nudging the strip. */
	.tab-count {
		display: inline-flex;
		align-items: center;
		min-width: 1.25rem;
		justify-content: center;
		padding: 0 var(--space-1);
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		line-height: 1.25rem;
		color: var(--color-ink-secondary);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-pill);
		font-variant-numeric: tabular-nums;
	}

	.more {
		position: relative;
		margin-left: auto;
	}

	.more-menu {
		position: absolute;
		top: calc(100% + var(--space-1));
		right: 0;
		z-index: 5;
		min-width: 10rem;
		display: flex;
		flex-direction: column;
		padding: var(--space-1);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		box-shadow: var(--shadow-lg);
		animation: rise var(--dur-enter) var(--ease-out);
	}

	.more-item {
		width: 100%;
		padding: var(--space-1) var(--space-2);
		border: 0;
		background: transparent;
		border-radius: var(--radius-sm);
		text-align: left;
		font-size: var(--text-sm);
		color: var(--color-ink);
		cursor: pointer;
	}

	.more-item:hover {
		background: var(--color-sunken);
	}

	.more-item-active {
		color: var(--color-active-ink);
		font-weight: var(--weight-semibold);
	}

	.pane-activity > :global(.timeline),
	.pane-activity > :global(.files-panel),
	.pane-activity > :global(.work-panel),
	.pane-activity > :global(.stack-panel),
	.pane-activity > :global(.screen-pane),
	.pane-activity > :global(.browser-pane) {
		flex: 1;
		min-height: 0;
	}

	/* A wide window can collapse the activity pane. The rule sits outside
	   the narrow query so a fold in landscape, which is wider than 640px,
	   can hide that column too. */
	.shell-body.shell-hide-inspector :global(.splitpane) {
		grid-template-columns: 1fr !important;
	}

	.shell-body.shell-hide-inspector :global(.splitpane .right),
	.shell-body.shell-hide-inspector :global(.splitpane .divider) {
		display: none;
	}

	/* TD-3701: one pane on a narrow viewport (chat + approval). Rail and
	   inspector stay in the DOM so optional reveal is a class, not a second
	   shell. Keep in sync with NARROW_VIEWPORT_PX / narrowMediaQuery(). */
	@media (max-width: 639px), (pointer: coarse) and (max-device-height: 499px) {
		/* A phone's width can't fit one row: the title and the tool buttons
		   stay on top and the session's bar (workspace, context gauge, cost,
		   state) takes a second row of its own that can wrap (TD-5109). */
		.shell-header {
			flex-wrap: wrap;
			height: auto;
			min-height: var(--header-height);
			padding: var(--space-2) var(--space-4);
			row-gap: var(--space-2);
		}

		.shell-header > :global(.titlebar) {
			order: 1;
			flex-basis: 100%;
			flex-wrap: wrap;
			row-gap: var(--space-2);
		}

		.shell-body:not(.shell-show-rail) :global(.rail) {
			display: none;
		}

		.shell-body:not(.shell-show-inspector) :global(.splitpane) {
			grid-template-columns: 1fr !important;
		}

		.shell-body:not(.shell-show-inspector) :global(.splitpane .right),
		.shell-body:not(.shell-show-inspector) :global(.splitpane .divider) {
			display: none;
		}

		/* The list of chats has the window to itself: the cards of the chat behind
		   it come back with that chat. A request for a yes leaves one line, which
		   leads to it (ApprovalBar.svelte, TD-5611). */
		.shell-body.shell-show-rail ~ :global(:is([data-part~='bar'], [data-part~='bar-folded']):not([data-part~='approval-strip'])) {
			display: none;
		}

		/* TD-5171: an open panel takes the whole width; splitting a phone's
		   screen with the chat squashed both. The chat stays mounted. */
		.shell-body.shell-show-rail :global(.rail) {
			flex: 1 1 100% !important;
			border-right: none;
		}

		.shell-body.shell-show-rail :global(.rail .resize-handle) {
			display: none;
		}

		.shell-body.shell-show-rail > :global(.splitpane) {
			display: none;
		}

		.shell-body.shell-show-inspector :global(.splitpane) {
			grid-template-columns: 1fr !important;
		}

		.shell-body.shell-show-inspector :global(.splitpane .left),
		.shell-body.shell-show-inspector :global(.splitpane .divider) {
			display: none;
		}
	}

	/* A phone on its side is too low for two rows, and most are wide enough
	   for one. */
	@media (pointer: coarse) and (max-device-height: 499px) and (min-width: 780px) {
		.shell-header {
			flex-wrap: nowrap;
			gap: var(--space-2);
			min-height: 0;
			padding-block: var(--space-1);
		}

		.shell-header > :global(.titlebar) {
			order: 0;
			flex: 0 1 auto;
			flex-wrap: nowrap;
			overflow: hidden;
		}
	}
</style>
