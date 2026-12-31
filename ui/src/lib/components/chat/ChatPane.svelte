<script lang="ts">
	// Chat pane (TD-1004, restyled TD-1604): conversation + composer held in
	// one centered column (max ≈760px) on wide windows. An empty conversation
	// shows the mascot (TD-5190) and the time-aware serif greeting with
	// suggestion chips (TD-1605) — hidden the moment messages exist,
	// including attach/replay with history, since both paths rebuild
	// chat.messages through the same store. Cancel
	// lives in the composer's send→stop morph; Esc cancels too (TD-1609).
	// Presentational composition only — protocol state lives in the stores:
	// the composer's attachment caps (TD-1709) come from the session store,
	// which reads them off boundary_update rather than inventing them.
	import { onMount } from "svelte";
	import {
		cancelTurn,
		chat,
		continueTurn,
		editQueuedMessage,
		initChat,
		keepDraft,
		removeHeldMessage,
		removeQueuedMessage,
		requestCompact,
		retryLastUserMessage,
		sendHeldMessage,
		sendQueuedNow,
		sendUserMessage,
		teardownChat,
	} from "../../chat-store.svelte.js";
	import { undeliveredLine } from "../../chat-delivery";
	import { isChatOpening, isChatUnheard } from "../../chat-opening.svelte.js";
	import { boxText, isNewChatBox, sendOnceOpen, setBoxText } from "../../new-chat-box.svelte.js";
	import { loadCommands, startCommands } from "../../commands.svelte.js";
	import { ws } from "../../connection-status.svelte.js";
	import { localWorkspacePath, session, setPlan } from "../../session-status.svelte.js";
	import { machineNameFor, sessionMachineUp } from "../../machines.svelte.js";
	import { unreachableNotice } from "../../machines";
	import { canSend, formatTurnDuration, showCancel } from "../../chat-store";
	import { retryLine } from "../../chat-retract";
	import { startFailureFix } from "../../failure-fix.svelte.js";
	import type { AttachmentDraft } from "../../attachments";
	import { parseCompactCommand } from "../../context-gauge";
	import { parsePlanCommand, type PlanCommand } from "../../plan-review";
	import { greetingForHour, SUGGESTIONS, withSuggestion } from "../../greeting";
	import { workingVerb } from "../../working-flavor";
	import { createAnnouncer, cutTurnLine } from "../../reply-announce";
	import Composer from "./Composer.svelte";
	import MessageList from "./MessageList.svelte";
	import BackgroundHost from "../backgrounds/BackgroundHost.svelte";
	import { setChatShown } from "../../backgrounds/store.svelte.js";
	import HeldMessages from "./HeldMessages.svelte";
	import QueuedMessages from "./QueuedMessages.svelte";
	import FolderTrustCard from "../FolderTrustCard.svelte";
	import TaskStrip from "./TaskStrip.svelte";
	import WorktreeNotice from "./WorktreeNotice.svelte";
	import { needsFolder, sessions } from "../../sessions.svelte.js";
	import { firstFolderCopy } from "../../projects";
	import { isTauri } from "../../open-file";
	import OpenFolderButton from "../OpenFolderButton.svelte";
	import { taskListFor } from "../../task-list-store.svelte.js";
	import { showTaskStrip } from "../../task-list";
	import { jobEnded } from "../../turn-ending";
	import { chatStatus } from "../../work-status.svelte.js";
	import GoalStrip from "./GoalStrip.svelte";
	import { goalFor } from "../../goal-store.svelte.js";
	import WakeupCard from "../WakeupCard.svelte";
	import Mascot from "../Mascot.svelte";
	import { bindWakeup, startWakeup } from "../../wakeup.svelte.js";
	import { look } from "../../looks/store.svelte.js";

	onMount(() => {
		initChat();
		const offWakeup = startWakeup();
		const offCommands = startCommands();
		const offFix = startFailureFix();
		return () => {
			teardownChat();
			offWakeup();
			offCommands();
			offFix();
		};
	});

	$effect(() => {
		// Slash commands are read from this computer's disk (TD-5015).
		const path = localWorkspacePath();
		if (path !== null) loadCommands(path);
	});

	// Another computer's session waits for that computer (TD-5015). Rows and
	// the transcript stay readable; only sending is held.
	const machineUp = $derived(sessionMachineUp(chat.sessionId));
	const machineName = $derived(machineNameFor(chat.sessionId));

	$effect(() => {
		bindWakeup(session.sessionId);
	});

	// Computed once per mount; the greeting isn't meant to tick live as the
	// hour rolls over mid-session.
	const greeting = greetingForHour(new Date().getHours());

	// The draft lives in the chat store so chips insert text without touching
	// the composer's internals — insert, never auto-send — and so it can be
	// kept per session through a restart (TD-5019).
	$effect(() => {
		keepDraft();
	});
	const sendable = $derived(canSend(chat.sessionId, ws.state, machineUp));
	/** Why a message can't go out right now, though it can be written (UI-07). */
	const sendHeld = $derived.by(() => {
		if (chat.sessionId === null || sendable || isNewChatBox()) return null;
		if (ws.state !== "connected") return "Reconnecting - your message will stay here";
		return machineName === null ? "Not reachable right now" : unreachableNotice(machineName);
	});
	// TD-5126: the bound chat's worktree, from the daemon's session list.
	const boundWorktree = $derived(
		sessions.rows.find((r) => r.sessionId === chat.sessionId)?.worktree ?? null,
	);

	// The background belongs to the start screen and goes when messages take
	// its place (TD-5531). A chat still on its way changes nothing yet: from
	// one chat to the next the background would flash up in between.
	$effect(() => {
		if (!isChatOpening(chat.sessionId)) setChatShown(chat.messages.length > 0);
	});
	$effect(() => () => setChatShown(false));

	// Working-line clock (TD-1713): ticks only while a first-token wait is in
	// flight, so the verb rotation and elapsed readout cost nothing at rest.
	let now = $state(Date.now());
	$effect(() => {
		if (!chat.awaitingFirstToken || chat.awaitingSince === null) return;
		now = Date.now();
		const tick = setInterval(() => {
			now = Date.now();
		}, 500);
		return () => clearInterval(tick);
	});
	const waitElapsedMs = $derived(chat.awaitingSince === null ? 0 : Math.max(0, now - chat.awaitingSince));

	// A chat picked from the list says which engine it runs on with its first
	// event. Until then nobody knows whose command a "/plan" is (TD-5553).
	const engineUnknown = $derived(session.engine === null && isChatUnheard(chat.sessionId) && !isNewChatBox());

	// `/compact [what to keep]` compacts instead of reaching the model
	// (TD-5109), and `/plan` turns read-only plan mode on or off (TD-5123).
	// Grok sessions keep their own slash commands.
	function submitDraft(text: string, attachments: readonly AttachmentDraft[]): void {
		if (isNewChatBox()) {
			sendOnceOpen({ text, files: attachments, send: () => submitDraft(text, attachments) });
			return;
		}
		const grokEngine = session.engine === "grok";
		const plan = grokEngine ? null : parsePlanCommand(text);
		if (plan !== null && (plan.kind === "send" || attachments.length === 0)) {
			runPlanCommand(plan, attachments);
			return;
		}
		const compact = grokEngine || attachments.length > 0 ? null : parseCompactCommand(text);
		if (compact === null) {
			sendUserMessage(text, attachments);
			return;
		}
		requestCompact(compact.guidance);
	}

	function runPlanCommand(plan: PlanCommand, attachments: readonly AttachmentDraft[]): void {
		if (plan.kind === "toggle") {
			setPlan(!session.planMode);
		} else if (plan.kind === "set") {
			if (plan.on !== session.planMode) setPlan(plan.on);
		} else {
			// Plan mode first, on the same connection, so the task's turn plans.
			if (!session.planMode) setPlan(true);
			sendUserMessage(plan.text, attachments, true);
		}
	}

	// TD-5508: said while the socket is down, and over a live one only once the
	// wait has gone long: an engine that is up confirms within moments.
	const undelivered = $derived.by(() => {
		const up = ws.state === "connected";
		return chat.undelivered && (!up || chat.turnStalled) ? undeliveredLine(up) : null;
	});

	// TD-5522: what the chat is doing now. The strip above the message box
	// says it with the to-do list; without a list, the line above it does.
	const status = $derived(chatStatus());
	const tasks = $derived(taskListFor(session.sessionId));
	/** A line of the status that is too long ends in dots in Modern and Retro;
	 *  its title says all of it (TD-5567). Classic lets it wrap. */
	const whole = (line: string): string | undefined => (look.current === "classic" ? undefined : line);
	const NO_ANSWER_YET = "No response yet — the model may be slow or unreachable.";
	const stepLine = $derived(
		// A turn that waits has a card, which says it better.
		status !== null && status.live && chat.serverWait === null && chat.agentWait === null && !showTaskStrip(tasks, true)
			? status.line
			: null,
	);

	// One sentence per turn for a screen reader: "Reply ready", or what went
	// wrong, when a turn ends with this chat on screen (TD-5411, A11Y-05).
	const announce = createAnnouncer();
	let announcement = $state("");
	$effect(() => {
		announcement = announce({
			sessionId: chat.sessionId,
			live: showCancel(chat.turnState),
			stalled: chat.turnStalled,
			serverWait: chat.serverWait !== null,
			agentWait: chat.agentWait,
			error: chat.lastTurnError,
			card: chat.lastTurnCard,
			engine: session.engine,
			undelivered,
			caughtUp: chat.caughtUp && ws.state === "connected",
		});
	});
	// A dropped socket replays the gap on reconnect: live again only after
	// that replay's replay_done (TD-5411).
	$effect(() => {
		if (ws.state !== "connected") chat.caughtUp = false;
	});
</script>

<div class="chat-pane" data-part="chat">
	<!-- The picked background's chat-pane layer (TD-5202): Classic's header
	     light and dust (TD-1750), click ripples. -->
	<BackgroundHost layer="chat" />
	<div class="column" data-part="chat-column">
		{#if isChatOpening(chat.sessionId)}
			<!-- TD-5511: the chat's log is still arriving. It is drawn once, at
			     its latest message; the words are for a wait long enough to
			     notice. -->
			<div class="opening" data-part="chat-opening" aria-busy="true"><p>Opening this chat…</p></div>
		{:else if chat.messages.length === 0}
			<div class="empty" data-part="chat-empty" aria-label="Getting started">
				<div class="hello" data-part="chat-hello">
					<!-- TD-5190: keyed on the session so every new chat gets the
					     entrance; asleep while nothing is live to answer. -->
					{#key chat.sessionId}
						<Mascot asleep={chat.sessionId === null} />
					{/key}
					<p class="greeting" data-part="chat-greeting title">{greeting}.</p>
				</div>
				{#if chat.sessionId === null}
					<!-- TD-1711: auto-bind refuses dead sessions, so a restart can
					     leave nothing live to bind. Point at the escape. -->
					{#if look.current !== 'classic' && needsFolder()}
						<p class="pointer" data-part="chat-pointer">{firstFolderCopy('home', isTauri())}</p>
						{#if isTauri()}<div data-part="chat-open-folder"><OpenFolderButton /></div>{/if}
					{:else}
						<p class="pointer" data-part="chat-pointer">Start a new session to begin.</p>
					{/if}
				{:else}
					{#if boundWorktree !== null}
						<WorktreeNotice sessionId={chat.sessionId} worktree={boundWorktree} />
					{/if}
					<div class="chips" data-part="chat-suggestions" role="group" aria-label="Suggestions">
						{#each SUGGESTIONS as suggestion (suggestion)}
							<button class="chip" data-part="chat-suggestion chip" type="button" onclick={() => setBoxText(withSuggestion(boxText(), suggestion))}>
								{suggestion}
							</button>
						{/each}
					</div>
				{/if}
			</div>
		{:else}
			<MessageList
				messages={chat.messages}
				turnLive={showCancel(chat.turnState)}
				serverWait={chat.serverWait}
				agentWait={chat.agentWait}
				onretry={retryLastUserMessage}
			/>
		{/if}
		<WakeupCard />
		<!-- TD-1607: fixed-height slot — the shimmer and the duration line
		     swap without ever nudging the composer. -->
		<!-- Not a live region: the working verb rotates. The status below says
		     what a reader needs, once per turn (TD-5411). -->
		<p class="sr-only" data-part="chat-sr-only" role="status">{announcement}</p>
		<!-- TD-5567: Modern keeps notices off this line and all below it, the
		     message box among it. On the start screen the box is in the middle. -->
		<div
			class="turn-status"
			data-part="chat-status"
			data-toasts-above={look.current === "modern" && chat.messages.length > 0 ? "" : undefined}
		>
			{#if undelivered !== null}
				<!-- TD-5508: the engine does not have the message, so nothing is
				     working on it. It goes out again on the reconnect. -->
				<span class="stalled" data-part="chat-status-stalled" title={whole(undelivered)}>{undelivered}</span>
			{:else if ws.state !== "connected" && sendHeld !== null}
				<span class="stalled" data-part="chat-status-stalled" title={whole(sendHeld)}>{sendHeld}</span>
			{:else if chat.turnStalled}
				<!-- TD-1713: 25s with no first token — stop shimmering, say what
				     we know. Cancel stays live below; the first delta recovers this. -->
				<span class="stalled" data-part="chat-status-stalled" title={whole(NO_ANSWER_YET)}>{NO_ANSWER_YET}</span>
			{:else if chat.awaitingFirstToken}
				<!-- TD-5159/TD-5183/TD-5233: the provider went quiet or cut the
				     reply off partway, or thinking used the output limit; the
				     daemon withdrew it and is asking again. -->
				<!-- TD-5530: the call failed and the engine waits before the next try. -->
				{@const doing = `${
					chat.tryingAgain
						? `Trying again (${chat.tryingAgain.attempt} of ${chat.tryingAgain.of})`
						: chat.retryingReply
							? retryLine(chat.retryReason)
							: workingVerb(waitElapsedMs)
				}…`}
				<span class="shimmer" data-part="chat-status-working" title={whole(doing)}>{doing}</span>
				{#if waitElapsedMs >= 2000}
					<span class="elapsed" data-part="chat-status-time">for {formatTurnDuration(waitElapsedMs / 1000)}</span>
				{/if}
			{:else if chat.lastTurnError === "interrupted_by_restart"}
				<!-- TD-5019 / TD-5604: the daemon sealed a turn a restart cut off.
				     Continue is an ordinary message the user sends; Grok chats say
				     plainly that Grok can't go on by itself. -->
				{@const cutLine = cutTurnLine(session.engine)}
				<span class="cut" data-part="chat-status-cut" title={whole(cutLine)}>{cutLine}</span>
				<button class="chip continue" data-part="chat-continue button" type="button" disabled={!sendable} onclick={continueTurn}>
					Continue
				</button>
			{:else if chat.lastTurnError === "stopped" && chat.lastTurnCard === null}
				<!-- TD-5417 (A11Y-03's Fix): a stopped turn, from Stop or Escape in
				     the message box, can be picked up again in one press. Continue
				     is an ordinary message, as after a restart. With a card the
				     person took the first version as it is (TD-5601). -->
				<span class="cut" data-part="chat-status-cut">Turn stopped</span>
				<button class="chip continue" data-part="chat-continue button" type="button" disabled={!sendable} onclick={continueTurn}>
					Continue
				</button>
			{:else if stepLine !== null}
				<span class="step" data-part="chat-status-step" title={stepLine}>{stepLine}</span>
			{/if}
		</div>
		<!-- TD-5122: the agent's task list, the phone's view of the plan.
		     Renders nothing while there is no unfinished list. -->
		<!-- TD-5124: the goal /goal set; gone once a done-check meets it. -->
		<GoalStrip goal={goalFor(session.sessionId)} />
		<TaskStrip items={tasks} {status} ended={jobEnded(chat.messages)} />
		<!-- TD-5155: what a restart left held, above the pane's own queue.
		     Renders nothing while nothing is held. -->
		<HeldMessages
			held={chat.held}
			disabled={!sendable}
			onsend={sendHeldMessage}
			onremove={removeHeldMessage}
		/>
		<!-- TD-1704: sits directly above the composer, between the turn status
		     and the card, so the rows read as "these go next". Renders nothing
		     at all while the queue is empty. -->
		<QueuedMessages
			queued={chat.queued}
			following={chat.following}
			disabled={!sendable}
			engine={session.engine}
			onsendnow={sendQueuedNow}
			onedit={editQueuedMessage}
			onremove={removeQueuedMessage}
			ontakeout={removeHeldMessage}
		/>
		{#if !machineUp && machineName !== null}
			<p class="machine-notice" data-part="chat-machine-notice" role="status">{unreachableNotice(machineName)}</p>
		{/if}
		<!-- TD-5529: one line, only while the project's own files wait. -->
		<FolderTrustCard />
		<Composer
			disabled={chat.sessionId === null}
			held={sendHeld}
			running={showCancel(chat.turnState) || chat.awaitingFirstToken || chat.reviewRunning}
			bind:value={boxText, setBoxText}
			bind:returned={chat.refusedSend}
			limits={session.attachmentLimits}
			allowImages={session.vision}
			imagesSource={session.visionSource}
			commandsWait={engineUnknown}
			onsubmit={submitDraft}
			oncancel={cancelTurn}
		/>
	</div>
</div>

<style>
	.chat-pane {
		position: relative;
		display: flex;
		flex-direction: column;
		height: 100%;
		min-height: 0;
		overflow: hidden;
		/* Transparent so the background shows through. AppShell's .pane-chat
		   wraps this pane and has to stay transparent too, or it paints the
		   page ground over the field. */
		background: transparent;
	}

	.column {
		position: relative;
		z-index: 1;
		flex: 1;
		min-height: 0;
		display: flex;
		flex-direction: column;
		/* Cards that wait can leave less than the message box needs: what does not
		   fit is cut at the top, and Stop is the last to go. */
		justify-content: flex-end;
		width: min(var(--chat-width), 100%);
		margin-inline: auto;
	}

	/* It has no place in the column: at its end it would add a line to scroll to. */
	.column > .sr-only {
		top: 0;
	}

	.empty {
		flex: 1;
		min-height: 0;
		display: flex;
		flex-direction: column;
		justify-content: center;
		gap: var(--space-6);
		padding: 0 var(--space-4);
	}

	.hello {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.opening {
		flex: 1;
		min-height: 0;
		display: grid;
		place-items: center;
	}

	/* Most chats open before this shows. */
	.opening p {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		animation: opening-note var(--dur-enter) var(--ease-out) 600ms backwards;
	}

	@keyframes opening-note {
		from {
			opacity: 0;
		}
	}

	.greeting {
		margin: 0;
		font-family: var(--font-display);
		font-size: var(--text-3xl);
		font-weight: var(--weight-title);
		letter-spacing: var(--tracking-display);
		line-height: var(--leading-tight);
		color: var(--color-ink);
	}

	.pointer {
		margin: 0;
		font-size: var(--text-base);
		color: var(--color-ink-secondary);
	}

	.chips {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
	}

	.chip {
		padding: var(--space-2) var(--space-3);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-pill);
		cursor: pointer;
		transition:
			color var(--transition-fast),
			border-color var(--transition-fast);
	}

	.chip:hover:not(:disabled) {
		color: var(--color-ink);
		border-color: var(--color-ink-muted);
	}

	/* Continue sits in the fixed-height turn-status slot, so it is a chip
	   with less vertical padding. */
	.continue {
		flex-shrink: 0;
		margin-left: var(--space-3);
		padding: var(--space-1) var(--space-3);
	}

	.continue:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}

	.cut {
		min-width: 0;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
		color: var(--color-ink-secondary);
	}

	/* Reserved height: shimmer and duration swap inside the slot, so neither
	   ever moves the composer. */
	.turn-status {
		display: flex;
		align-items: center;
		height: calc(var(--space-6) + var(--space-2));
		padding: 0 var(--space-4);
		font-size: var(--text-sm);
	}

	.machine-notice {
		margin: 0;
		padding: var(--space-2) var(--space-4);
		font-size: var(--text-sm);
		color: var(--color-ink-muted);
	}

	/* The elapsed tail of the Working line — quieter than the verb itself. */
	.elapsed {
		margin-left: var(--space-2);
		color: var(--color-ink-muted);
	}

	/* TD-5522: the running step, where the working line was a moment ago. */
	.step {
		min-width: 0;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
		color: var(--color-ink-secondary);
	}

	/* Stall honesty (TD-1713): static and secondary — a report, not an alarm. */
	.stalled {
		color: var(--color-ink-secondary);
	}

	/* Warm shimmer sweeping left to right via a moving gradient clipped to
	   the glyphs themselves. Reduced motion holds the edge color still. */
	.shimmer {
		background: linear-gradient(
			100deg,
			var(--color-ink-muted) 40%,
			var(--color-ink) 50%,
			var(--color-ink-muted) 60%
		);
		background-size: 200% 100%;
		-webkit-background-clip: text;
		background-clip: text;
		color: transparent;
		animation: shimmer-sweep 1.6s steps(24) infinite; /* 15 a second, not 60: WebKit sleeps between steps */
	}

	@keyframes shimmer-sweep {
		from {
			background-position: 100% 0;
		}
		to {
			background-position: -100% 0;
		}
	}

	@media (prefers-reduced-motion: reduce) {
		.shimmer {
			animation: none;
			background: none;
			color: var(--color-ink-muted);
		}
	}

	/* A phone on its side: the slot's line belongs to the chat until there is
	   something to say. */
	@media (pointer: coarse) and (max-device-height: 499px) {
		.turn-status:not(:has(*)) {
			height: var(--space-2);
		}
	}
</style>
