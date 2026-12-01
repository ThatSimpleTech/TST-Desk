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
	import { composing } from '../../ime';
	import { forkFrom, requestCompact, setBranch } from "../../chat-store.svelte.js";
	import { openRestore, takeUnsentEdit } from "../../rewind-store.svelte.js";
	import { hasReasoning } from "../../reasoning-disclosure.svelte.js";
	import Icon from "../Icon.svelte";
	import AttachmentChips from "./AttachmentChips.svelte";
	import FileCards from "./FileCards.svelte";
	import Markdown from "./Markdown.svelte";
	import ReasoningBlock from "./ReasoningBlock.svelte";
	import ToolFold from "./ToolFold.svelte";
	import CheckFold from "./CheckFold.svelte";
	import NoticeRow from "./NoticeRow.svelte";
	import StoppedShort from "./StoppedShort.svelte";

	let {
		message,
		first = false,
		last = false,
		turnLive = false,
		onretry,
		oncontinue,
	}: {
		message: ChatMessage;
		/** First row of the conversation: suppresses the turn hairline. */
		first?: boolean;
		/** Last row of the conversation that is somebody's message, notices aside:
		 * Continue is offered here only (TD-5428). */
		last?: boolean;
		/** A turn is in flight: retry stands down (TD-1606). */
		turnLive?: boolean;
		onretry?: () => void;
		oncontinue?: () => void;
	} = $props();

	let editing = $state(false);
	let editDraft = $state("");
	/** TD-5125: Edit and resend also puts the files back to this turn. */
	let restoreToo = $state(false);

	function startEdit(): void {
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
			.writeText(message.text)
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
	class:user={message.role === "user"}
	class:turn-start={message.role === "user" && !first}
>
	{#if message.role === "notice"}
		<NoticeRow {message} />
	{:else if message.role === "assistant"}
		<div class="assistant-msg">
			<!-- JOURNEY1-10: who wrote this reply, as the daemon said. -->
			{#if message.author}<p class="author">{tierLabel(message.author.tier)} · {message.author.model}</p>{/if}
			<!-- TD-1902: thinking above the answer, folded. -->
			{#if hasReasoning(message)}<ReasoningBlock {message} />{/if}
			{#if parts !== undefined && parts.length > 0}
				<!-- Chronological: text segments and tool folds in arrival
				     order, so a tool that ran after the last text renders
				     after it instead of above the whole answer. -->
				{#each parts as part, i (i)}
					{#if part.kind === "tool"}
						<ToolFold messageId={message.id} block={part.tool} complete={message.complete} />
						{#if part.tool.name === "send_file"}<FileCards block={part.tool} live={!message.complete} />{/if}
					{:else if part.kind === "check"}
						<CheckFold check={part.check} />
					{:else if part.text !== ""}
						<Markdown text={part.text} live={!message.complete && i === lastTextIndex} />
						<!-- The caret marks the answer being written. Over an
						     empty body during a reasoning phase it would be a
						     lie: that text streams into the block above, not
						     into `text` (TD-1901). Likewise a row ending in a
						     running tool shows life in the fold, not here. -->
						{#if !message.complete && i === lastTextIndex && endsInText}<span
								class="cursor"
								aria-hidden="true">▍</span
							>{/if}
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
						aria-hidden="true">▍</span
					>{/if}
			{/if}
			{#if message.stoppedShort}
				<StoppedShort offer={last && !turnLive} {oncontinue} />
			{/if}
			{#if message.complete}
				<div class="actions">
					<button
						class="action"
						type="button"
						title={copied ? "Copied" : "Copy markdown"}
						aria-label="Copy message as markdown"
						onclick={copyMarkdown}
					>
						<Icon name={copied ? "check" : "copy"} size={14} />
					</button>
					<button
						class="action"
						type="button"
						title={turnLive ? "Retry is available when the turn ends" : "Retry — resend your last message"}
						aria-label="Retry: resend your last message"
						disabled={turnLive}
						onclick={() => onretry?.()}
					>
						<Icon name="retry" size={14} />
					</button>
					<span class="stamp">{formatClock(message.at)}</span>
				</div>
			{/if}
		</div>
	{:else}
		<div class="bubble">
			{#if editing}
				<textarea
					class="edit"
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
					<label class="restore-too">
						<input type="checkbox" bind:checked={restoreToo} />
						Restore files to here too
					</label>
				{/if}
				<div class="edit-actions">
					<button class="action" type="button" onclick={commitEdit}>Save</button>
					<button class="action" type="button" onclick={() => (editing = false)}>Cancel</button>
				</div>
			{:else if message.text !== ""}
				<!-- CHAT-04: your own words exactly as you typed and sent them. Not
				     markdown: Vec<String>, a leading #, __init__.py and line breaks
				     all stay as they are. Svelte escapes it, so nothing in it runs. -->
				<p class="user-text">{message.text}</p>
			{/if}
			<!-- A row with no number (a chat whose history could not be lined up,
			     TD-5201) offers only what goes by its turn id: Edit, a branch switch
			     and Summarize from here name the turn by its number. -->
			{#if !editing && (message.userIndex !== undefined || message.turnId !== undefined)}
				<div class="branch">
					{#if message.userIndex !== undefined}
						{#if (message.siblingCount ?? 1) > 1}
							<button
								class="action"
								type="button"
								disabled={turnLive || (message.siblingIndex ?? 0) <= 0}
								aria-label="Previous branch"
								onclick={() =>
									setBranch(message.userIndex!, (message.siblingIndex ?? 0) - 1)}
							>
								<Icon name="chevron-left" size={14} />
							</button>
							<span class="stamp"
								>{(message.siblingIndex ?? 0) + 1}/{message.siblingCount}</span
							>
							<button
								class="action"
								type="button"
								disabled={turnLive ||
									(message.siblingIndex ?? 0) + 1 >= (message.siblingCount ?? 1)}
								aria-label="Next branch"
								onclick={() =>
									setBranch(message.userIndex!, (message.siblingIndex ?? 0) + 1)}
							>
								<Icon name="chevron-right" size={14} />
							</button>
						{/if}
						<button
							class="action"
							type="button"
							disabled={turnLive}
							aria-label="Edit message"
							onclick={startEdit}>Edit</button
						>
						<!-- TD-5109: the model's copy shrinks; this window keeps
						     showing every message. -->
						<button
							class="action"
							type="button"
							disabled={turnLive}
							title="Swap this message and everything after it for a short summary in the model's context. The chat here still shows them."
							onclick={() => requestCompact("", message.userIndex)}>Summarize from here</button
						>
					{/if}
					<!-- TD-5125: the files only; the conversation stays. The dialog
					     shows what goes before anything is written. -->
					{#if message.turnId !== undefined}
						<button
							class="action"
							type="button"
							disabled={turnLive}
							title="Put back the files the agent changed after this message. You see what it undoes first."
							onclick={() => openRestore(message.turnId!, message.userIndex ?? null)}
							>Restore files to here</button
						>
					{/if}
				</div>
			{/if}
			{#if message.attachments !== undefined}
				<!-- TD-1709: the row shows what went with it. No remove control —
				     a message already sent cannot lose a file it carried. -->
				<div class="sent-attachments">
					<AttachmentChips chips={message.attachments} label="Files sent with this message" />
				</div>
			{/if}
		</div>
	{/if}
</div>

<style>
	.row {
		display: flex;
	}

	.row.user {
		justify-content: flex-end;
	}

	/* A hairline, not a bubble, marks where one turn ends and the next
	   begins. */
	.turn-start {
		margin-top: var(--space-2);
		padding-top: var(--space-5);
		border-top: var(--border-width) solid var(--color-hairline);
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
	.assistant-msg:focus-within .actions {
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
		outline: 2px solid var(--color-accent);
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

	.bubble {
		max-width: 80%;
		padding: var(--space-2) var(--space-4);
		border-radius: var(--radius-lg);
		border-bottom-right-radius: var(--radius-sm);
		background: var(--color-user-bubble);
		color: var(--color-ink);
		font-size: var(--text-base);
		line-height: var(--leading-normal);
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

	.edit-actions,
	.branch {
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
		color: var(--color-accent);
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

	.user-text + .sent-attachments {
		margin-top: var(--space-2);
	}

	/* JOURNEY1-10: who wrote the reply. Quiet: it is a fact, not a heading. */
	.author {
		margin: 0 0 var(--space-1);
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}
</style>
