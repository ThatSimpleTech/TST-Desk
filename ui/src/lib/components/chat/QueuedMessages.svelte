<script lang="ts">
	// Queued messages (TD-1704): the rows for messages composed while a turn
	// held the loop. Each row is its own edit surface — typing in it replaces
	// the text that will be sent — and carries send-now (hand it over ahead of
	// the rows before it) and remove.
	//
	// The whole strip lives inside one `showQueue` guard, so an empty queue
	// contributes no element, no border and no reserved height above the
	// composer. The container is invisible because it does not exist.
	//
	// A row sent with Send now while a turn runs (TD-5112) stays here, read
	// only and without buttons, saying it waits for the next step, until the
	// daemon hands it to the turn and it moves into the transcript.
	//
	// So does what follows a turn that goes on after a restart (TD-5587). The
	// daemon has it, begins it by itself, and still gives it back: Remove.
	import { droppedNote, FOLLOWS, type HeldMessage } from "../../chat-held";
	import { showQueue, waitingLabel, type QueuedMessage } from "../../chat-queue";
	import { FreshPress } from "../../fresh-press";
	import Icon from "../Icon.svelte";

	let {
		queued,
		following = [],
		disabled = false,
		engine = null,
		onsendnow,
		onedit,
		onremove,
		ontakeout,
	}: {
		queued: QueuedMessage[];
		following?: HeldMessage[];
		/** No daemon to ask for a row of `following`. */
		disabled?: boolean;
		engine?: "native" | "grok" | null;
		onsendnow: (id: string) => void;
		onedit: (id: string, text: string) => void;
		onremove: (id: string) => void;
		/** Remove for a row of `following`. */
		ontakeout?: (id: string) => void;
	} = $props();

	// The next row can move to where the first one was: a press for that one's
	// buttons is no press for these (TD-5611).
	const press = new FreshPress();
	const first = $derived(`${following[0]?.id} ${queued[0]?.id}`);
	$effect.pre(() => {
		void first;
		press.changed();
	});
</script>

{#if showQueue(queued, following)}
	<div class="queue" data-part="queue" role="list" aria-label="Queued messages" {@attach press.watch}>
		{#each following as row (row.id)}
			{@const note = droppedNote(row.imagesDropped)}
			<div class="row waiting" data-part="queue-row row" data-state="waiting" role="listitem" aria-label="Sent message">
				<p class="text sent" data-part="queue-text">{row.text.trim() === "" ? "Attached files" : row.text}</p>
				<span class="state" data-part="queue-state" role="status">{note === null ? FOLLOWS : `${FOLLOWS}. ${note}`}</span>
				<button
					class="act"
					data-part="queue-act button"
					type="button"
					title="Remove from queue"
					aria-label="Remove from queue"
					disabled={disabled || row.pending}
					onclick={() => ontakeout?.(row.id)}
				>
					<Icon name="x" size={14} />
				</button>
			</div>
		{/each}
		{#each queued as row (row.id)}
			{#if row.waiting}
				<div class="row waiting" data-part="queue-row row" data-state="waiting" role="listitem" aria-label="Sent message">
					<p class="text sent" data-part="queue-text">{row.text}</p>
					<span class="state" data-part="queue-state" role="status">{waitingLabel(engine)}</span>
				</div>
			{:else}
				<div class="row" data-part="queue-row row" role="listitem">
					<!-- A textarea, not an input: an input silently drops the newlines
					     of a multi-line message the moment it round-trips. -->
					<textarea
						class="text"
						data-part="queue-text field"
						rows="1"
						aria-label="Queued message"
						value={row.text}
						oninput={(event) => onedit(row.id, event.currentTarget.value)}
					></textarea>
					<button
						class="act"
						data-part="queue-act button"
						type="button"
						title="Send now — the agent reads it at its next step"
						aria-label="Send now"
						onclick={() => onsendnow(row.id)}
					>
						<Icon name="arrow-up" size={14} />
					</button>
					<button
						class="act"
						data-part="queue-act button"
						type="button"
						title="Remove from queue"
						aria-label="Remove from queue"
						onclick={() => onremove(row.id)}
					>
						<Icon name="x" size={14} />
					</button>
				</div>
			{/if}
		{/each}
	</div>
{/if}

<style>
	.queue {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		padding: 0 var(--space-4) var(--space-2);
	}

	/* Quieter than the composer card below it: these are waiting, not active. */
	.row {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		padding: var(--space-1) var(--space-1) var(--space-1) var(--space-3);
		background: var(--color-sunken);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-lg);
	}

	.row:focus-within {
		border-color: var(--color-field-focus);
	}

	.text {
		flex: 1;
		resize: none;
		overflow-y: auto;
		max-height: calc(var(--space-16) + var(--space-4));
		padding: var(--space-1) 0;
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		line-height: var(--leading-normal);
		color: var(--color-ink-secondary);
		background: transparent;
		border: none;
		outline: none;
	}

	/* Sent and out of the person's hands: no focus ring, no edit surface. */
	.waiting {
		padding-right: var(--space-3);
		border-style: dashed;
	}

	.sent {
		margin: 0;
		white-space: pre-wrap;
		overflow-wrap: anywhere;
	}

	.state {
		flex-shrink: 0;
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	.act {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		flex-shrink: 0;
		width: var(--space-6);
		height: var(--space-6);
		color: var(--color-ink-muted);
		background: transparent;
		border: none;
		border-radius: var(--radius-round);
		cursor: pointer;
		transition:
			color var(--transition-fast),
			background var(--transition-fast);
	}

	.act:hover {
		color: var(--color-ink);
		background: var(--color-lifted);
	}

	.act:focus-visible {
		outline: var(--focus-ring);
		outline-offset: 1px;
	}
</style>
