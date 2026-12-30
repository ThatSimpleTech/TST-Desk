<script lang="ts">
	// Transient toasts (TD-1008): self-expiring notices for failures that don't
	// block — rate limits, provider 5xx, context overflow. Each auto-dismisses
	// on the store's timer; a tap anywhere on it is the manual path (TD-5611), and
	// its cross for keys and screen readers. Lives in a fixed stack so it never
	// displaces the workspace layout.
	import { modal } from './modal-open.svelte.js';
	import { toasts, dismiss } from './notifications.svelte.js';
	import { readAloud } from './read-aloud.svelte.js';
	import Icon from './components/Icon.svelte';
	import { session } from './session-status.svelte.js';
	import { watchClearance } from './toast-clearance';

	// TD-5529: above the line that asks about this project's files.
	let clear = $state(0);
	$effect(() => {
		void session.folderTrust;
		if (toasts.length === 0) return;
		return watchClearance((px) => (clear = px));
	});

	// A look can give the stack a row of its own where there is no room beside the
	// chat, as Modern does on a phone: this is how high that row is (TD-5575).
	let height = $state(0);
	$effect(() => {
		if (toasts.length === 0) return;
		const { style } = document.documentElement;
		style.setProperty('--toasts-height', `${height}px`);
		return () => void style.removeProperty('--toasts-height');
	});

	// Clear of read aloud's Stop, which sits below an open dialog (TD-5538).
	const overStop = $derived(modal.open && readAloud.messageId !== null);

	/** Not at the end of a drag that marked some of its words, to copy them. */
	function tapped(id: number, toast: HTMLElement): void {
		const marked = window.getSelection();
		if (marked === null || marked.isCollapsed || !marked.containsNode(toast, true)) dismiss(id);
	}
</script>

{#if toasts.length > 0}
	<!-- Stays live over a modal (TD-5405): it paints above one on purpose.
	     A toast is no reason to park the Browser pane's page (TD-5471). -->
	<div
		class="toast-stack"
		data-part="toasts"
		class:over-stop={overStop}
		data-state={overStop ? 'raised' : undefined}
		style:--clear="{clear}px"
		style:--own-height="{height}px"
		bind:offsetHeight={height}
		role="status"
		aria-live="polite"
		data-modal-live
		data-browser-ignore
	>
		{#each toasts as toast (toast.id)}
			<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
			<div class="toast" data-part="toast card" onclick={(event) => tapped(toast.id, event.currentTarget)}>
				<span class="dot" data-part="toast-dot dot" aria-hidden="true"></span>
				<div class="toast-text" data-part="toast-text">
					<span class="toast-title" data-part="toast-title">{toast.title}</span>
					<span class="toast-body" data-part="toast-body"
						>{toast.body}{#if toast.code}{' '}<span class="toast-code" data-part="toast-code">{toast.code}</span>{/if}</span
					>
				</div>
				<button
					class="toast-close"
					data-part="toast-close icon-button"
					type="button"
					aria-label="Dismiss {toast.title}"
					onclick={() => dismiss(toast.id)}><Icon name="x" size={14} /></button
				>
			</div>
		{/each}
	</div>
{/if}

<style>
	.toast-stack {
		position: fixed;
		/* With little room over a card it stays on the screen, over the header. */
		bottom: min(calc(var(--clear, 0px) + var(--space-4)), calc(100% - var(--own-height, 0px) - var(--space-2)));
		right: var(--space-4);
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		width: min(22rem, calc(100vw - var(--space-8)));
		z-index: 100;
	}

	.over-stop {
		bottom: calc(var(--space-4) + var(--space-8) + var(--space-2));
	}

	.toast {
		display: flex;
		align-items: flex-start;
		gap: var(--space-2);
		padding: var(--space-3);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-lg);
		box-shadow: var(--shadow-lg);
		/* Slides in from the edge it lives on; a toast that pops reads as an
		   alarm, one that arrives reads as a note. */
		animation: slide-in var(--dur-enter) var(--ease-out);
	}

	.dot {
		width: var(--dot-size);
		height: var(--dot-size);
		border-radius: var(--radius-dot);
		background: var(--color-warn);
		margin-top: var(--space-1);
		flex-shrink: 0;
	}

	.toast-text {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		min-width: 0;
		flex: 1;
	}

	.toast-title {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
	}

	.toast-body {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		line-height: 1.4;
		/* Long tokens in copy (config paths, error codes) wrap, never overflow. */
		overflow-wrap: break-word;
	}

	/* On the last line of the sentence, where there is room. */
	.toast-code {
		font-family: var(--font-mono);
		font-size: 0.85em;
		color: var(--color-ink-muted);
	}

	.toast-close {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		background: transparent;
		border: 0;
		padding: var(--space-1);
		border-radius: var(--radius-sm);
		line-height: 1;
		color: var(--color-ink-muted);
		cursor: pointer;
		flex-shrink: 0;
	}

	.toast-close:hover {
		color: var(--color-ink);
		background: var(--color-sunken);
	}
</style>
