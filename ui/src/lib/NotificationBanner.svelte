<script lang="ts">
	// Blocking notifications (TD-1008): persistent banners for failures the
	// user must act on before work continues — missing/rejected API key, cap
	// pauses, session failures. Sits under the shell header so it's visible
	// from anywhere, and carries the "copy diagnostics" action (redacted
	// report — states, versions, recent event types only, never content, args,
	// or paths) for the report-it path in error copy.
	import { banners, dismiss, copyDiagnostics, notify } from './notifications.svelte.js';
	import { ws, daemon, sendToDaemon } from './connection-status.svelte.js';
	import { session } from './session-status.svelte.js';
	import { resumePausedSession } from './resume-paused';

	let copiedId = $state<number | null>(null);

	async function copyFor(id: number): Promise<void> {
		const ok = await copyDiagnostics({
			ws: ws.state,
			daemonState: daemon.state,
			daemonRestart: daemon.restart,
		});
		if (ok) {
			copiedId = id;
			setTimeout(() => {
				if (copiedId === id) copiedId = null;
			}, 2000);
		} else {
			notify('clipboard', {
				severity: 'toast',
				title: 'Copy failed',
				body: 'The clipboard is unavailable. The diagnostics are visible in the daemon log.',
			});
		}
	}
</script>

{#if banners.length > 0}
	<div class="banner-strip" data-part="banners" role="alert">
		{#each banners as banner (banner.id)}
			<div class="nb" data-part="banner card" data-state={banner.key.startsWith('paused:') ? 'paused' : undefined}>
				<span class="dot" data-part="banner-dot dot" aria-hidden="true"></span>
				<div class="nb-text" data-part="banner-text">
					<span class="nb-title" data-part="banner-title">{banner.title}</span>
					<span class="nb-body" data-part="banner-body">{banner.body}</span>
				</div>
				<div class="nb-actions" data-part="banner-actions actions">
					{#if session.state === 'paused' && session.sessionId}
						<button
							class="nb-action"
							data-part="banner-action banner-resume button"
							type="button"
							onclick={() => resumePausedSession(session.sessionId, session.state, sendToDaemon)}
							>Resume</button
						>
					{/if}
					<button class="nb-action" data-part="banner-action button" type="button" onclick={() => copyFor(banner.id)}>
						{copiedId === banner.id ? 'Copied' : 'Copy diagnostics'}
					</button>
					<button
						class="nb-close"
						data-part="banner-close icon-button"
						type="button"
						aria-label="Dismiss {banner.title}"
						onclick={() => dismiss(banner.id)}>&times;</button
					>
				</div>
			</div>
		{/each}
	</div>
{/if}

<style>
	.banner-strip {
		display: flex;
		flex-direction: column;
		flex-shrink: 0;
	}

	.nb {
		display: flex;
		align-items: flex-start;
		gap: var(--space-3);
		padding: var(--space-3) var(--space-6);
		background: var(--color-sunken);
		border-bottom: var(--border-width) solid var(--color-hairline);
		/* The stripe was written against a token nothing declares and lived on
		   its fallback; the vocabulary test in tokens.test.ts now says so. */
		border-left: 3px solid var(--color-err);
	}

	.dot {
		width: var(--dot-size);
		height: var(--dot-size);
		border-radius: var(--radius-dot);
		background: var(--color-err);
		margin-top: var(--space-1);
		flex-shrink: 0;
	}

	.nb-text {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		min-width: 0;
		flex: 1;
	}

	.nb-title {
		font-size: var(--text-sm);
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
	}

	.nb-body {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		line-height: 1.4;
		overflow-wrap: break-word;
	}

	.nb-actions {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		flex-shrink: 0;
	}

	.nb-action {
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-link);
		background: transparent;
		border: var(--border-width) solid var(--color-link);
		border-radius: var(--radius-md);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.nb-action:hover {
		background: var(--color-primary);
		color: var(--color-on-primary);
	}

	.nb-close {
		background: transparent;
		border: 0;
		font-size: var(--text-lg);
		line-height: 1;
		color: var(--color-ink-muted);
		cursor: pointer;
	}

	.nb-close:hover {
		color: var(--color-ink);
	}

	/* On a phone the buttons go under the text, which then has the whole width. */
	@media (max-width: 639px) {
		.nb {
			flex-wrap: wrap;
			padding-inline: var(--space-4);
		}

		.nb-text {
			flex-basis: calc(100% - var(--space-8));
		}

		.nb-actions {
			width: 100%;
		}

		.nb-close {
			margin-left: auto;
		}
	}

	@media (pointer: coarse) and (max-device-height: 499px) {
		.nb {
			padding: var(--space-2) var(--space-4);
		}
	}
</style>
