<script lang="ts">
	// Virtualized conversation history (TD-1004).
	//
	// @tanstack/svelte-virtual windows the rows — a thousand-message session
	// renders only what's near the viewport, with dynamic measurement for
	// variable-height markdown. Auto-scroll follows new content while pinned
	// and stops the moment the user scrolls up; the jump button re-pins.
	// TD-5469: it follows any growth of the conversation (thinking, tool
	// calls, notes, rows measured late), not only the reply's text.
	import { untrack } from "svelte";
	import { createVirtualizer } from "@tanstack/svelte-virtual";
	import {
		createAutoScroll,
		innerScroll,
		isAtBottom,
		observeSize,
		type AutoScroll,
	} from "../../autoscroll.svelte";
	import type { ChatMessage } from "../../chat-store";
	import type { ProviderWait, TurnWaitsFor } from "../../protocol";
	import FailureCard from "./FailureCard.svelte";
	import MessageBubble from "./MessageBubble.svelte";
	import AgentWaitCard from "./AgentWaitCard.svelte";
	import ServerWaitCard from "./ServerWaitCard.svelte";
	import { openFailure } from "../../chat-failure";
	import Icon from "../Icon.svelte";
	import { chatJump } from "../../chat-jump.svelte.js";
	import { look } from "../../looks/store.svelte.js";
	import { registerTranscript, scrollBy, transcriptKey } from "../../transcript-keys";

	/** Beyond the height of any chat, in px. */
	const PAST_THE_END = 1e9;
	/** The list is shown this long after it opened, at rest or not. */
	const PLACE_MS = 500;
	/** Frames without a change that count as at rest: rows drawn in one are
	 *  measured after it, and move the list in the next. */
	const REST_FRAMES = 3;

	let {
		messages,
		turnLive = false,
		serverWait = null,
		agentWait = null,
		onretry,
	}: {
		messages: ChatMessage[];
		/** A turn is in flight — message actions use it to stand retry down (TD-1606). */
		turnLive?: boolean;
		/** The turn waits for its model server: a card under the last row. */
		serverWait?: ProviderWait | null;
		/** What the agent waits for before it goes on (TD-5602). */
		agentWait?: TurnWaitsFor | null;
		onretry?: () => void;
	} = $props();

	let scrollEl: HTMLDivElement | null = $state(null);
	// The conversation's full height (the virtualizer's sizer): it grows as
	// rows arrive and as rows are measured, which is what pinned follows.
	let sizerEl: HTMLDivElement | null = $state(null);
	let auto: AutoScroll | null = $state(null);
	// The list has come to rest where it opens, and may be seen.
	let placed = $state(false);
	// The row a jump landed on, ringed for a moment so the eye finds it.
	let targetId: string | null = $state(null);
	// The last jump this list answered — a fresh mount must not replay one.
	let answeredJump = untrack(() => chatJump.nonce);

	// Initial count is 0 on purpose — the $effect below is the source of
	// truth and re-sets options reactively whenever the conversation grows.
	const virtualizer = createVirtualizer<HTMLDivElement, HTMLDivElement>({
		count: 0,
		getScrollElement: () => scrollEl,
		estimateSize: () => 96,
		getItemKey: (index: number) => messages[index]?.id ?? index,
		overscan: 6,
		// Past any end: the first rows drawn are the last ones (TD-5511), not
		// the top of the chat on its way down.
		initialOffset: PAST_THE_END,
	});

	// Keep the virtualizer in sync as the conversation grows.
	//
	// The dependencies are read explicitly and the store call is untracked,
	// which is load-bearing: `$virtualizer` is a store, so reading it here
	// would subscribe this effect to it, and `setOptions` notifies that
	// store's subscribers. The effect would then re-trigger itself forever —
	// Svelte reports it as `effect_update_depth_exceeded`, and because the
	// error is thrown out of the runtime it stops processing *any* further
	// updates, so the whole window goes unresponsive rather than just the
	// transcript (TD-1012).
	$effect(() => {
		const count = messages.length;
		void scrollEl;
		untrack(() => {
			$virtualizer.setOptions({
				count,
				getScrollElement: () => scrollEl,
				estimateSize: () => 96,
				getItemKey: (index: number) => messages[index]?.id ?? index,
				overscan: 6,
			});
		});
	});

	$effect(() => {
		if (scrollEl === null) return;
		const instance = createAutoScroll(scrollEl, observeSize(sizerEl, scrollEl), innerScroll(scrollEl));
		auto = instance;
		return () => {
			instance.destroy();
			auto = null;
		};
	});

	// While pinned the list is held to the bottom, so the virtualizer must not
	// also correct the scroll as rows are measured (TD-5511): it adds to the
	// offset it last heard of, from before the list went to the bottom, which
	// threw the view up the chat and read as the reader scrolling away.
	// Unpinned, its own rule keeps what the reader looks at in place.
	$effect(() => {
		const pinned = auto?.pinned ?? true;
		untrack(() => {
			// Set on the instance: assigning through `$virtualizer` would write
			// the store, which is read-only.
			const list = $virtualizer;
			list.shouldAdjustScrollPositionOnItemSizeChange = pinned ? () => false : undefined;
		});
	});

	// Shown once it rests at the bottom (TD-5511). Rows start at a guessed
	// height, so the first frames still move as they are measured.
	$effect(() => {
		const el = scrollEl;
		if (el === null) return;
		let height = -1;
		let still = 0;
		let frame = requestAnimationFrame(first);
		const late = setTimeout(show, PLACE_MS);
		function show(): void {
			cancelAnimationFrame(frame);
			// A window nobody sees draws no frames, so `first` has not run.
			if (height < 0) place();
			placed = true;
		}
		/** The virtualizer hears where the list is only when it scrolls, and a
		 *  chat that fits never does: it kept drawing the last rows of a chat
		 *  past its end, without the first ones. */
		function place(): void {
			auto?.maybeFollow();
			el?.dispatchEvent(new Event("scroll"));
		}
		function first(): void {
			place();
			check();
		}
		function check(): void {
			if (el === null) return;
			const rests = el.scrollHeight === height && isAtBottom(el.scrollTop, el.clientHeight, height, 1);
			still = rests ? still + 1 : 0;
			height = el.scrollHeight;
			if (still === REST_FRAMES) show();
			else frame = requestAnimationFrame(check);
		}
		return () => {
			cancelAnimationFrame(frame);
			clearTimeout(late);
		};
	});

	// Follow new content while pinned. Track both the count and the streaming
	// tail's text so growth mid-stream follows too, and the tail's file
	// cards, so a card that lands at the bottom stays in view (TD-5144).
	$effect(() => {
		const last = messages[messages.length - 1];
		void messages.length;
		void last?.text;
		void last?.tools?.reduce((count, tool) => count + (tool.files?.length ?? 0), 0);
		untrack(() => auto?.maybeFollow());
	});

	// A message of the person's own joins the list.
	const sentId = $derived(messages.findLast((message) => message.role === "user")?.id);
	$effect(() => {
		if (sentId !== undefined) untrack(() => auto?.messageSent());
	});

	// Dynamic row measurement: virtual-core reads data-index off the node.
	function measure(node: HTMLDivElement) {
		$virtualizer.measureElement(node);
		return {
			destroy() {
				$virtualizer.measureElement(null);
			},
		};
	}

	// Jump-to-turn from the Activity pane (navigation round, 2026-09). The
	// nonce is the trigger; the list finds the user message that opened the
	// turn and scrolls it to the top. A turn above the end unpins auto-scroll
	// first, so the jump button appears and neither the rows measured on the way
	// nor the stream take the reader back down (TD-5469). Messages and the
	// virtualizer are read untracked so growth mid-stream cannot replay the jump.
	$effect(() => {
		const nonce = chatJump.nonce;
		const turnId = chatJump.turnId;
		if (nonce === 0 || nonce === answeredJump || turnId === null) return;
		answeredJump = nonce;
		const index = untrack(() =>
			messages.findIndex((m) => m.role === "user" && m.turnId === turnId),
		);
		if (index < 0) return;
		const id = untrack(() => messages[index]?.id ?? null);
		untrack(() => {
			auto?.leaveFor($virtualizer.getOffsetForIndex(index, "start")?.[0] ?? 0);
			$virtualizer.scrollToIndex(index, { align: "start" });
		});
		targetId = id;
		const timer = setTimeout(() => {
			targetId = null;
		}, 1800);
		return () => clearTimeout(timer);
	});

	// Older messages came in front of the first one (TD-5597): the reader stays
	// at that one, and scrolls up into what came.
	let firstId: string | undefined;
	$effect(() => {
		const before = firstId;
		firstId = messages.find((message) => message.notice !== "truncated")?.id;
		if (before === undefined || before === firstId) return;
		untrack(() => {
			const index = messages.findIndex((message) => message.id === before);
			if (index <= 0) return;
			auto?.leaveFor($virtualizer.getOffsetForIndex(index, "start")?.[0] ?? 0);
			$virtualizer.scrollToIndex(index, { align: "start" });
		});
	});

	$effect(() => registerTranscript(scrollEl, (top) => auto?.keyTo(top)));

	// The focused transcript scrolls itself (TD-5410): WebKit on macOS and
	// Linux gives a focused scroller no keys of its own when it holds
	// focusable children. A key pressed on a button inside a message is that
	// button's.
	function onScrollKey(event: KeyboardEvent): void {
		if (event.target !== scrollEl) return;
		const action = transcriptKey(event);
		if (action !== null && scrollBy(action, scrollEl)) event.preventDefault();
	}

	function speaker({ role, fromApp }: ChatMessage): string {
		if (role === "user" && !fromApp) return "You";
		if (role === "assistant") return "Agent";
		return "Notice";
	}

	/** Only label an assistant reply's model when it changed mid-chat. */
	function authorChanged(index: number): boolean {
		const cur = messages[index];
		if (!cur || cur.role !== "assistant" || !cur.author) return false;
		for (let i = index - 1; i >= 0; i--) {
			const prev = messages[i];
			if (prev.role === "assistant" && prev.author) {
				return prev.author.model !== cur.author.model || prev.author.tier !== cur.author.tier;
			}
		}
		return false;
	}
</script>

<div class="list-wrap" data-part="chat-list">
	<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions
	     -- a scroll region is focusable, and scrolls on its keys, so the
	     keyboard can read it (WCAG 2.1.1, TD-5410). -->
	<div
		class="scroll"
		data-part="chat-scroll"
		bind:this={scrollEl}
		role="region"
		aria-label="Conversation"
		tabindex="0"
		onkeydown={onScrollKey}
	>
		<!-- A feed of messages, each an article named by who wrote it, with its
		     place in the whole list: rows outside the window are not in the
		     DOM, so the count comes from here (TD-5411, A11Y-05). -->
		<div
			class="sizer"
			data-part="chat-turns"
			class:sizer--placing={!placed}
			bind:this={sizerEl}
			role="feed"
			aria-label="Messages"
			aria-busy={turnLive}
			style="height: {$virtualizer.getTotalSize()}px;"
		>
			<!-- A fork or a branch switch shortens the list before the effect
			     above re-counts the virtualizer, so for one render it can still
			     hand back rows past the end, and a bubble with no message threw. -->
			{#each $virtualizer.getVirtualItems().filter((row) => row.index < messages.length) as row (row.key)}
				<!-- No `data-part` here: with one, each row that scrolls in would
				     make the browser weigh every part of the chat anew
				     (looks/modern.css, at the top). -->
				<div
					class="row"
					class:row--target={row.key === targetId}
					data-state={row.key === targetId ? 'target' : undefined}
					role="article"
					aria-label={speaker(messages[row.index])}
					aria-posinset={row.index + 1}
					aria-setsize={messages.length}
					data-index={row.index}
					use:measure
					style="transform: translateY({row.start}px);"
				>
					<MessageBubble
						message={messages[row.index]}
						first={row.index === 0}
						showAuthor={authorChanged(row.index)}
						{turnLive}
						{onretry}
					/>
					{#if messages[row.index].failure}
						{@const failure = messages[row.index].failure!}
						<FailureCard {failure} open={!turnLive && failure === openFailure(messages)} />
					{/if}
					{#if serverWait !== null && row.index === messages.length - 1}
						<ServerWaitCard waiting={serverWait} />
					{:else if agentWait !== null && row.index === messages.length - 1}
						<AgentWaitCard waiting={agentWait} />
					{/if}
				</div>
			{/each}
		</div>
	</div>
	{#if auto !== null && !auto.pinned}
		<!-- TD-5567: Modern keeps notices off it too (see chat-status in ChatPane). -->
		<button
			class="jump"
			data-part="chat-jump button button-primary"
			data-toasts-above={look.current === "modern" ? "" : undefined}
			type="button"
			onclick={() => auto?.jumpToLatest()}
		>
			<Icon name="chevron-down" size={14} /> Jump to latest
		</button>
	{/if}
</div>

<style>
	.list-wrap {
		position: relative;
		flex: 1;
		min-height: 0;
		/* Squeezed to nothing, the list's padding still showed a line of it,
		   drawn over whatever came next. */
		overflow: hidden;
	}

	.scroll {
		height: 100%;
		overflow-y: auto;
		/* Reserving the gutter keeps the scrollbar's arrival from reflowing
		   the conversation — part of the no-layout-jump criterion. */
		scrollbar-gutter: stable;
		padding: var(--space-4);
	}

	.sizer {
		position: relative;
		width: 100%;
	}

	.sizer--placing {
		opacity: 0;
	}

	.row {
		position: absolute;
		top: 0;
		left: 0;
		width: 100%;
		padding-bottom: var(--space-3);
	}

	/* A jump's landing row: ringed in accent for a moment. Drawn as an
	   overlay inside the row's own box (minus the gap below it), so the
	   list's edges never clip it. */
	.row--target::before {
		content: "";
		position: absolute;
		inset: 0 0 var(--space-3) 0;
		border: 2px solid var(--color-active-mark);
		border-radius: var(--radius-lg);
		pointer-events: none;
		animation: settle var(--dur-enter) var(--ease-out);
	}

	@keyframes settle {
		from {
			opacity: 0;
			transform: scale(1.02);
		}
		to {
			opacity: 1;
			transform: none;
		}
	}

	.jump {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		position: absolute;
		bottom: var(--space-4);
		left: 50%;
		transform: translateX(-50%);
		padding: var(--space-2) var(--space-4);
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-on-primary);
		background: var(--color-primary);
		border: none;
		border-radius: var(--radius-pill);
		box-shadow: var(--shadow-md);
		cursor: pointer;
		transition: background var(--transition-fast);
	}

	.jump:hover {
		background: var(--color-primary-hover);
	}

	/* A phone on its side: every line counts. */
	@media (pointer: coarse) and (max-device-height: 499px) {
		.scroll {
			padding-block: var(--space-2) 0;
		}
	}
</style>
