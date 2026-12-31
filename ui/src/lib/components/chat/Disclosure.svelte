<script lang="ts">
	// Shared fold chrome for reasoning and tool blocks (TD-1902).
	// Presentational: the caller owns expanded/live/label and the body.
	import type { Snippet } from 'svelte';
	import Icon from '../Icon.svelte';
	import { states } from '../../looks/parts';

	let {
		expanded,
		live = false,
		label,
		plain = false,
		part,
		ontoggle,
		children,
	}: {
		expanded: boolean;
		live?: boolean;
		label: string;
		/** The body holds rows of its own, not one block of text. */
		plain?: boolean;
		/** What the row is, for a look: `chat-tool`, `chat-thinking` (TD-5567). */
		part?: string;
		ontoggle: () => void;
		children: Snippet;
	} = $props();
</script>

<div class="fold" data-part={part === undefined ? 'chat-fold' : `${part} chat-fold`} class:live data-state={states({ live, open: expanded })}>
	<button class="summary" data-part="chat-fold-summary row-button" type="button" aria-expanded={expanded} onclick={ontoggle}>
		<span class="chevron" data-part="chat-fold-chevron" class:open={expanded} data-state={expanded ? 'open' : undefined} aria-hidden="true">
			<Icon name="chevron-down" size={11} />
		</span>
		<span class="label" data-part="chat-fold-label" class:shimmer={live} data-state={live ? 'working' : undefined}>{label}</span>
	</button>
	{#if expanded}
		<div class="body" data-part="chat-fold-body" class:plain data-state={plain ? 'plain' : undefined}>{@render children()}</div>
	{/if}
</div>

<style>
	.fold {
		margin-bottom: var(--space-3);
	}

	.summary {
		display: inline-flex;
		align-items: center;
		gap: var(--space-2);
		padding: var(--space-1) 0;
		border: none;
		background: transparent;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		cursor: pointer;
	}

	.summary:hover .label {
		color: var(--color-ink);
	}

	.chevron {
		display: inline-flex;
		transform: rotate(-90deg);
		transition: transform var(--transition-fast);
	}

	.chevron.open {
		transform: rotate(0deg);
	}

	.body {
		margin-top: var(--space-2);
		padding-left: var(--space-3);
		border-left: var(--border-width) solid var(--color-hairline);
		font-size: var(--text-sm);
		line-height: var(--leading-relaxed);
		color: var(--color-ink-muted);
		white-space: pre-wrap;
		user-select: text;
	}

	.body.plain {
		white-space: normal;
	}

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
		animation: fold-shimmer 1.6s steps(24) infinite; /* 15 a second, not 60: WebKit sleeps between steps */
	}

	@keyframes fold-shimmer {
		from {
			background-position: 100% 0;
		}
		to {
			background-position: -100% 0;
		}
	}

	@media (prefers-reduced-motion: reduce) {
		.chevron {
			transition: none;
		}

		.shimmer {
			animation: none;
			background: none;
			color: var(--color-ink-muted);
		}
	}
</style>
