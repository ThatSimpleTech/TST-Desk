<script lang="ts">
	// One conversation message (TD-1004, restyled TD-1603). Assistant messages
	// render full-width on the canvas — no bubble, no avatar — with a hairline
	// opening each new turn. User messages keep a right-aligned warm-tan
	// bubble at ≈80% max width. The streaming caret takes the accent.
	//
	// Completed assistant messages carry a hover-only action bar (TD-1606):
	// copy the markdown source, retry (resend the last user message), and the
	// message timestamp. The bar also surfaces on focus-within so the buttons
	// are keyboard-reachable with visible focus.
	//
	// A user row that carried attachments shows them as chips (TD-1709).
	//
	// A send_file call's cards sit right after its fold, outside it, so they
	// stay when the fold collapses (TD-5144).
	import { tierLabel } from '../../chat-events';
	import type { ChatMessage } from "../../chat-store";
	import { CORRECTED, MASKED_NOTE, standingText } from "../../chat-message";
	import { composing } from '../../ime';
	import { readAloud } from "../../read-aloud.svelte.js";
	import { chat, forkFrom, loadPart, requestCompact, setBranch } from "../../chat-store.svelte.js";
	import { openRestore, takeUnsentEdit } from "../../rewind-store.svelte.js";
	import { replyRows } from "../../reply-parts";
	import { hasReasoning, hasThinkingParts } from "../../reasoning-disclosure.svelte.js";
	import Icon from "../Icon.svelte";
	import AttachmentChips from "./AttachmentChips.svelte";
	import FileCards from "./FileCards.svelte";
	import FirstVersionRow from "./FirstVersionRow.svelte";
	import Markdown from "./Markdown.svelte";
	import ReasoningBlock from "./ReasoningBlock.svelte";
	import SteeringWrittenRow from "./SteeringWrittenRow.svelte";
	import ThinkingFold from "./ThinkingFold.svelte";
	import ToolFold from "./ToolFold.svelte";
	import ToolRunFold from "./ToolRunFold.svelte";
	import WorkNotes from "./WorkNotes.svelte";
	import CheckFold from "./CheckFold.svelte";
	import TodoNoteRow from "./TodoNoteRow.svelte";
	import TurnEndingRow from "./TurnEndingRow.svelte";
	import LoadPart from "./LoadPart.svelte";
	import NoticeRow from "./NoticeRow.svelte";
	import ResumedRow from "./ResumedRow.svelte";
	import ReadAloudButton from "./ReadAloudButton.svelte";
	import ReadAloudNote from "./ReadAloudNote.svelte";
	import { states } from "../../looks/parts";

	let {
		message,
		first = false,
		showAuthor = false,
		turnLive = false,
		onretry,
	}: {
		message: ChatMessage;
		/** First row of the conversation: suppresses the turn hairline. */
		first?: boolean;
		/** Only print the per-reply model header when the model changed mid-chat. */
		showAuthor?: boolean;
		/** A turn is in flight: retry stands down (TD-1606). */
		turnLive?: boolean;
		onretry?: () => void;
	} = $props();

	let editing = $state(false);
	let editDraft = $state("");
	/** TD-5125: Edit and resend also puts the files back to this turn. */
	let restoreToo = $state(false);

	function startEdit(): void {
		// Of a message that was cut, the whole is what gets edited (TD-5597).
		if (message.part !== undefined) {
			loadPart(message.id, startEdit);
			return;
		}
		editDraft = message.text;
		restoreToo = false;
		editing = true;
	}

	function commitEdit(): void {
		if (message.userIndex === undefined) return;
		const text = editDraft.trim();
		if (text === "" || text === message.text) {
			editing = false;
			return;
		}
		// The restore dialog shows what goes, then resends once the files are back.
		if (restoreToo && message.turnId !== undefined) {
			openRestore(message.turnId, message.userIndex, text);
			editing = false;
			return;
		}
		if (forkFrom(message.userIndex, text)) editing = false;
	}

	// TD-5125: a restore dialog that closes without resending (cancelled,
	// refused, or the fork never went out) hands the edited text back here,
	// with the box still ticked as the person left it.
	$effect(() => {
		if (message.turnId === undefined) return;
		const text = takeUnsentEdit(message.turnId);
		if (text === null) return;
		editDraft = text;
		restoreToo = true;
		editing = true;
	});

	let copied = $state(false);
	let copiedTimer: ReturnType<typeof setTimeout> | null = null;

	function copyMarkdown(): void {
		navigator.clipboard
			.writeText(standingText(message))
			.then(() => {
				copied = true;
				if (copiedTimer !== null) clearTimeout(copiedTimer);
				copiedTimer = setTimeout(() => {
					copied = false;
				}, 1500);
			})
			.catch(() => {
				// Clipboard unavailable (permissions) — nothing to offer.
			});
	}

	/** Local HH:MM — display-only hover detail, not data. */
	function formatClock(at: number): string {
		const d = new Date(at);
		const hh = String(d.getHours()).padStart(2, "0");
		const mm = String(d.getMinutes()).padStart(2, "0");
		return `${hh}:${mm}`;
	}

	// Ordered parts: only the trailing text segment is still streaming, so
	// only it renders live — earlier segments are sealed and hydrate. The
	// caret belongs to the trailing segment, and only when the row itself
	// ends in text: a row ending in a running tool already shows life in
	// the fold's shimmer.
	const parts = $derived(message.parts);
	// A message that joins the turn closes this row, and the check goes on (TD-5601).
	const checking = $derived(turnLive && (!message.complete || chat.firstVersion === message.id));
	const reply = $derived(replyRows(parts ?? [], message.complete, checking));
	const lastResumed = $derived(parts?.findLastIndex((part) => part.kind === "resumed") ?? -1);
	const lastTextIndex = $derived.by(() => {
		if (parts === undefined) return -1;
		for (let i = parts.length - 1; i >= 0; i--) {
			const part = parts[i];
			if (part.kind === "text" && part.text !== "") return i;
		}
		return -1;
	});
	const endsInText = $derived(
		parts !== undefined &&
			lastTextIndex >= 0 &&
			lastTextIndex === parts.length - 1,
	);
</script>

<div
	class="row"
	data-part="message"
	class:user={message.role === "user"}
	class:turn-start={message.role === "user" && !first}
	data-state={states({ own: message.role === "user", "turn-start": message.role === "user" && !first })}
>
	{#if message.role === "notice"}
		<NoticeRow {message} />
	{:else if message.fromApp}
		<!-- TD-5602: a background command ended, and the agent goes on by itself. -->
		<p class="from-app" data-part="message-resumed" role="note">{message.text}</p>
	{:else if message.role === "assistant"}
		<div class="assistant-msg" data-part="message-reply">
			{#if showAuthor && message.author}<p class="author" data-part="message-author">{tierLabel(message.author.tier)} · {message.author.model}</p>{/if}
			<!-- TD-1902: thinking above the answer, folded. -->
			<!-- TD-5470: a row that keeps its thinking as ordered parts shows each
			     step's in place below; only an older row gets the one block. -->
			{#if hasReasoning(message) && !hasThinkingParts(message)}<ReasoningBlock {message} />{/if}
			{#if parts !== undefined && parts.length > 0}
				<!-- Chronological: text segments and tool folds in arrival
				     order, so a tool that ran after the last text renders
				     after it instead of above the whole answer. -->
				{#each reply.rows as row (row.index)}
					{#if row.kind === "run"}
						<ToolRunFold messageId={message.id} name={row.name} blocks={row.blocks} complete={message.complete} />
					{:else}{@const part = row.part}{@const i = row.index}
					{#if part.kind === "reasoning"}
						<ThinkingFold messageId={message.id} index={i} part={part.thinking} complete={message.complete} />
					{:else if part.kind === "tool"}
						<ToolFold messageId={message.id} block={part.tool} complete={message.complete} />
						{#if part.tool.name === "send_file"}<FileCards block={part.tool} live={!message.complete} />{/if}
					{:else if part.kind === "check"}
						<CheckFold check={part.check} />
					{:else if part.kind === "todo" && part.todo.result !== undefined}
						<FirstVersionRow path={part.todo.result} />
					{:else if part.kind === "todo"}
						<TodoNoteRow note={part.todo} />
					{:else if part.kind === "goal"}
						<TodoNoteRow goal={part.goal} />
					{:else if part.kind === "moved"}
						<p class="moved" class:corrected={part.line === CORRECTED} data-part="message-moved" role="note">{part.line}</p>
					{:else if part.kind === "resumed"}
						<ResumedRow live={turnLive && !message.complete && i === lastResumed} />
					{:else if part.kind === "steers"}
						<SteeringWrittenRow written={part.written} />
					{:else if part.kind === "text" && part.text !== ""}
						<Markdown text={part.text} live={!message.complete && i === lastTextIndex} />
						<!-- The caret marks the answer being written. Over an
						     empty body during a reasoning phase it would be a
						     lie: that text streams into the block above, not
						     into `text` (TD-1901). Likewise a row ending in a
						     running tool shows life in the fold, not here. -->
						{#if !message.complete && i === lastTextIndex && endsInText}<span
								class="cursor"
								data-part="message-cursor"
								aria-hidden="true">▍</span
							>{/if}
					{/if}
					{/if}
				{/each}
				{#if reply.notes.length + reply.after.length > 0}<WorkNotes messageId={message.id} notes={reply.notes} after={reply.after} />{/if}
				{#each reply.closing as part, i (i)}
					{#if part.kind === "ending"}
						<TurnEndingRow ending={part.ending} messageId={message.id} />
					{:else if part.kind === "not_loaded"}
						<p class="closing-note not-loaded" data-part="message-note" role="note">Ran without {part.files}</p>
					{/if}
				{/each}
			{:else}
				{#if message.tools}
					{#each message.tools as block (block.toolCallId)}
						<ToolFold messageId={message.id} {block} complete={message.complete} />
						{#if block.name === "send_file"}<FileCards {block} live={!message.complete} />{/if}
					{/each}
				{/if}
				<Markdown text={message.text} live={!message.complete} />
				<!-- The caret marks the answer being written. Over an empty body during
				     a reasoning phase it would be a lie: that text streams into the
				     block above, not into `text` (TD-1901). -->
				{#if !message.complete && message.text !== ""}<span
						class="cursor"
						data-part="message-cursor"
						aria-hidden="true">▍</span
					>{/if}
			{/if}
			<LoadPart {message} label="Show the whole message" />
			{#if message.complete}
				<div class="actions" data-part="message-actions actions" class:held={readAloud.messageId === message.id} data-state={readAloud.messageId === message.id ? 'held' : undefined}>
					<button
						class="action"
						data-part="message-action icon-button"
						type="button"
						title={copied ? "Copied" : "Copy markdown"}
						aria-label="Copy message as markdown"
						onclick={copyMarkdown}
					>
						<Icon name={copied ? "check" : "copy"} size={14} />
					</button>
					<button
						class="action"
						data-part="message-action icon-button"
						type="button"
						title={turnLive ? "Retry is available when the turn ends" : "Retry — resend your last message"}
						aria-label="Retry: resend your last message"
						disabled={turnLive}
						onclick={() => onretry?.()}
					>
						<Icon name="retry" size={14} />
					</button>
					{#if readAloud.voice !== null && message.text.trim() !== ""}
						<ReadAloudButton messageId={message.id} text={standingText(message)} />
					{/if}
					{#if message.at !== null}
						<span class="stamp" data-part="message-stamp">{formatClock(message.at)}</span>
					{/if}
				</div>
				<ReadAloudNote messageId={message.id} />
			{/if}
		</div>
	{:else}
		<div class="user-wrap" data-part="message-own">
			<div class="bubble" data-part="message-bubble">
				{#if editing}
					<textarea
						class="edit"
						data-part="message-edit field"
						aria-label="Edit message"
						bind:value={editDraft}
						onkeydown={(e) => {
							if (composing(e)) return;
							if (e.key === 'Enter' && !e.shiftKey) {
								e.preventDefault();
								commitEdit();
							}
							if (e.key === 'Escape') {
								e.preventDefault(); // the edit box is the layer (TD-5406)
								editing = false;
							}
						}}
					></textarea>
					{#if message.turnId !== undefined}
						<label class="restore-too" data-part="message-restore-too check-label">
							<input data-part="checkbox" type="checkbox" bind:checked={restoreToo} />
							Restore files to here too
						</label>
					{/if}
					<div class="edit-actions" data-part="message-edit-actions actions">
						<button class="action" data-part="message-edit-save button" type="button" onclick={commitEdit}>Save</button>
						<button class="action" data-part="message-edit-cancel button" type="button" onclick={() => (editing = false)}>Cancel</button>
					</div>
				{:else if message.text !== ""}
					<!-- CHAT-04: your own words exactly as you typed and sent them. Not
					     markdown: Vec<String>, a leading #, __init__.py and line breaks
					     all stay as they are. Svelte escapes it, so nothing in it runs. -->
					<p class="user-text" data-part="message-text">{message.text}</p>
					{#if message.masked}<p class="masked" data-part="message-note" role="note">{MASKED_NOTE}</p>{/if}
					<LoadPart {message} label="Show the whole message" />
				{/if}
				{#if message.attachments !== undefined}
					<!-- TD-1709: the row shows what went with it. No remove control —
					     a message already sent cannot lose a file it carried. -->
					<div class="sent-attachments" data-part="message-attachments">
						<AttachmentChips chips={message.attachments} label="Files sent with this message" />
					</div>
				{/if}
			</div>
			<!-- Compact hover/focus icon toolbar matching assistant actions; branch
			     pager stays visible whenever siblings exist. -->
			{#if !editing && (message.userIndex !== undefined || message.turnId !== undefined)}
				<div class="user-bar" data-part="message-own-bar">
					{#if message.userIndex !== undefined && (message.siblingCount ?? 1) > 1}
						<span class="branch-pager" data-part="message-branch-pager">
							<button
								class="action"
								data-part="message-action icon-button"
								type="button"
								disabled={turnLive || (message.siblingIndex ?? 0) <= 0}
								aria-label="Previous branch"
								title="Previous branch"
								onclick={() =>
									setBranch(message.userIndex!, (message.siblingIndex ?? 0) - 1)}
							>
								<Icon name="chevron-left" size={14} />
							</button>
							<span class="stamp" data-part="message-stamp"
								>{(message.siblingIndex ?? 0) + 1}/{message.siblingCount}</span
							>
							<button
								class="action"
								data-part="message-action icon-button"
								type="button"
								disabled={turnLive ||
									(message.siblingIndex ?? 0) + 1 >= (message.siblingCount ?? 1)}
								aria-label="Next branch"
								title="Next branch"
								onclick={() =>
									setBranch(message.userIndex!, (message.siblingIndex ?? 0) + 1)}
							>
								<Icon name="chevron-right" size={14} />
							</button>
						</span>
					{/if}
					<span class="user-actions" data-part="message-own-actions">
						{#if message.userIndex !== undefined}
							<button
								class="action"
								data-part="message-action icon-button"
								type="button"
								disabled={turnLive}
								title="Edit message"
								aria-label="Edit message"
								onclick={startEdit}
							>
								<Icon name="pencil" size={14} />
							</button>
							<button
								class="action"
								data-part="message-action icon-button"
								type="button"
								disabled={turnLive}
								title="Summarize from here — condense earlier messages in model context"
								aria-label="Summarize from here"
								onclick={() => requestCompact("", message.userIndex)}
							>
								<Icon name="compress" size={14} />
							</button>
						{/if}
						{#if message.turnId !== undefined}
							<button
								class="action"
								data-part="message-action icon-button"
								type="button"
								disabled={turnLive}
								title="Restore files to here — previews changes first"
								aria-label="Restore files to here"
								onclick={() => openRestore(message.turnId!, message.userIndex ?? null)}
							>
								<Icon name="history" size={14} />
							</button>
						{/if}
					</span>
				</div>
			{/if}
		</div>
	{/if}
</div>

<style>
	.from-app {
		margin: var(--space-1) 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		overflow-wrap: anywhere;
	}

	.closing-note,
	.moved {
		overflow-wrap: anywhere;
		margin: var(--space-1) 0;
		font-size: var(--text-sm);
		color: var(--color-ink-muted);
	}
	.moved {
		color: var(--color-ink);
	}

	.moved.corrected {
		margin-top: var(--space-4);
		font-weight: var(--weight-semibold);
	}

	.row {
		display: flex;
	}

	.row.user {
		justify-content: flex-end;
	}

	/* A hairline, not a bubble, marks where one turn ends and the next
	   begins. */
	.turn-start {
		margin-top: var(--turn-gap);
		padding-top: var(--turn-pad);
		border-top: var(--turn-line);
	}

	.assistant-msg {
		width: 100%;
		color: var(--color-ink);
	}

	/* Hover-only action bar; focus-within keeps it keyboard-honest. The slot
	   height is reserved so the reveal never reflows the transcript. */
	.actions {
		display: flex;
		align-items: center;
		gap: var(--space-1);
		height: calc(var(--space-6) + var(--space-1));
		margin-top: var(--space-1);
		opacity: 0;
		transition: opacity var(--transition-fast);
	}

	.assistant-msg:hover .actions,
	.assistant-msg:focus-within .actions,
	.actions.held {
		opacity: 1;
	}

	.action {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		padding: var(--space-1);
		color: var(--color-ink-muted);
		background: transparent;
		border: none;
		border-radius: var(--radius-sm);
		cursor: pointer;
	}

	.action:hover:not(:disabled) {
		color: var(--color-ink);
		background: var(--color-sunken);
	}

	.action:focus-visible {
		outline: var(--focus-ring);
		outline-offset: 1px;
	}

	.action:disabled {
		opacity: 0.45;
		cursor: default;
	}

	.stamp {
		margin-left: var(--space-1);
		font-size: var(--text-xs);
		font-family: var(--font-mono);
		color: var(--color-ink-muted);
	}

	.user-wrap {
		display: flex;
		flex-direction: column;
		align-items: flex-end;
		max-width: 80%;
	}

	.bubble {
		max-width: 100%;
		padding: var(--space-2) var(--space-4);
		border: var(--bubble-line);
		border-radius: var(--bubble-radius);
		border-bottom-right-radius: var(--bubble-tail-radius);
		background: var(--color-user-bubble);
		color: var(--color-ink);
		font-size: var(--text-base);
		line-height: var(--leading-normal);
	}

	.user-bar {
		display: flex;
		align-items: center;
		justify-content: flex-end;
		gap: var(--space-1);
		min-height: calc(var(--space-6) + var(--space-1));
		margin-top: var(--space-1);
	}

	.branch-pager,
	.user-actions {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
	}

	.user-actions {
		opacity: 0;
		transition: opacity var(--transition-fast);
	}

	.user-wrap:hover .user-actions,
	.user-wrap:focus-within .user-actions {
		opacity: 1;
	}

	@media (hover: none) {
		.actions,
		.user-actions {
			opacity: 0.75;
		}
	}

	.edit {
		width: 100%;
		min-height: 4rem;
		font: inherit;
		color: inherit;
		background: var(--color-ground);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-2);
	}

	.edit-actions {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: var(--space-1);
		margin-top: var(--space-2);
	}

	.restore-too {
		display: flex;
		align-items: center;
		gap: var(--space-1);
		margin-top: var(--space-2);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	/* Only spaced when there is text above it — an attachment-only message
	   should not open with a gap. */

	.cursor {
		display: inline-block;
		color: var(--color-live-ink);
		animation: blink 1s step-start infinite;
	}

	@keyframes blink {
		50% {
			opacity: 0;
		}
	}

	@media (prefers-reduced-motion: reduce) {
		.cursor {
			animation: none;
		}
	}
	.user-text {
		margin: 0;
		white-space: pre-wrap;
		overflow-wrap: anywhere;
	}

	.masked {
		margin: var(--space-1) 0 0;
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	.user-text + .sent-attachments,
	.masked + .sent-attachments {
		margin-top: var(--space-2);
	}

	/* JOURNEY1-10: who wrote the reply. Quiet: it is a fact, not a heading. */
	.author {
		margin: 0 0 var(--space-1);
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}
</style>
