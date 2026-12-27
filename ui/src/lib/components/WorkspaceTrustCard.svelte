<script lang="ts">
	// Workspace config trust card (TD-5113). A `.tst/config.yaml` that came
	// with the workspace and loosens the packaged defaults waits here, with
	// every loosened setting shown, until the user trusts or declines it.
	// Until then the daemon runs the session on the defaults.
	import {
		decideWorkspaceTrust,
		followingRemoteSession,
		session,
	} from '../session-status.svelte.js';
	import AskMark from './AskMark.svelte';
	import { trustCardMode } from '../workspace-trust';
	import RetroSign from './RetroSign.svelte';

	const mode = $derived(trustCardMode(session.configTrust));
	const remote = $derived(followingRemoteSession());
	// The declined notice opens into the same list, so the user can change
	// their mind. Closed again whenever the daemon re-announces.
	let reviewing = $state(false);
	$effect(() => {
		void session.configTrust;
		reviewing = false;
	});
</script>

{#if mode !== 'hidden' && session.configTrust !== null}
	<footer class="trust-bar" data-part="trust-bar bar" aria-label="Workspace config trust">
		{#if mode === 'ask' || reviewing}
			<article class="card" data-part="trust-card card" aria-label="Trust this workspace's config?">
				<RetroSign name="warn" />
				<header class="card-head" data-part="trust-card-head card-head">
					<AskMark icon="folder" />
					<span class="card-title" data-part="trust-card-title card-title title">Trust this workspace's config?</span>
					<span class="badge" data-part="trust-badge badge">
						{session.configTrust.loosened.length} setting{session.configTrust.loosened
							.length === 1
							? ''
							: 's'}
					</span>
				</header>
				<p class="lede" data-part="trust-lede hint">
					<code>.tst/config.yaml</code> overrides default settings for this workspace.
				</p>
				{#if session.configTrust.setup_command}
					<div class="runs" data-part="trust-runs" role="note">
						<p class="runs-head" data-part="trust-runs-head">Trusting runs this command</p>
						<code class="runs-command" data-part="trust-runs-command code">{session.configTrust.setup_command}</code>
						<p class="runs-when" data-part="trust-runs-when">
							Runs now and again each time a new chat starts, without prompting.
						</p>
					</div>
				{/if}
				<ul class="rules" data-part="trust-rules list">
					{#each session.configTrust.loosened as item, i (`${item.key}-${i}`)}
						<li class="rule" data-part="trust-rule row">
							<span class="rule-key" data-part="trust-rule-key">{item.key}</span>
							<span class="rule-value" data-part="trust-rule-value">{item.value}</span>
							<span class="rule-default" data-part="trust-rule-default">default: {item.default}</span>
						</li>
					{/each}
				</ul>
				{#if remote}
					<p class="lede" data-part="trust-lede hint">Decide on the computer this session runs on.</p>
				{:else}
					<footer class="card-actions" data-part="trust-card-actions card-actions actions">
						<button
							class="btn btn--accept"
							data-part="trust-accept button button-primary"
							type="button"
							onclick={() => decideWorkspaceTrust(true)}>Trust and apply</button
						>
						<button
							class="btn btn--reject"
							data-part="trust-reject button"
							type="button"
							onclick={() => decideWorkspaceTrust(false)}>Keep defaults</button
						>
					</footer>
				{/if}
			</article>
		{:else}
			<div class="notice" data-part="trust-notice notice">
				<span>Workspace config not applied.</span>
				<button class="btn btn--link" data-part="trust-button link-button" type="button" onclick={() => (reviewing = true)}
					>Review</button
				>
			</div>
		{/if}
	</footer>
{/if}

<style>
	.trust-bar {
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
		padding: var(--space-3) var(--space-4);
		border-top: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
		max-height: 40%;
		overflow-y: auto;
		flex-shrink: 0;
	}

	.card {
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
		padding: var(--space-4);
		background: var(--color-ground);
		border: var(--border-width) solid var(--color-hairline);
		border-left: var(--space-1) solid var(--color-warn);
		border-radius: var(--radius-md);
		box-shadow: var(--shadow-sm);
	}

	.card-head {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
	}

	.card-title {
		font-size: var(--text-sm);
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
	}

	.badge {
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		padding: var(--space-1) var(--space-2);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-pill);
		color: var(--color-ink-secondary);
		flex-shrink: 0;
	}

	.lede {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		line-height: var(--leading-normal);
	}

	.rules {
		margin: 0;
		padding: 0;
		list-style: none;
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.rule {
		display: grid;
		grid-template-columns: minmax(0, 1fr) minmax(0, 2fr) minmax(0, 1fr);
		gap: var(--space-2);
		padding: var(--space-2) var(--space-3);
		background: var(--color-sunken);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		font-size: var(--text-xs);
	}

	.rule-key,
	.rule-value {
		font-family: var(--font-mono);
		color: var(--color-ink);
		word-break: break-all;
	}

	.rule-key {
		font-weight: var(--weight-semibold);
	}

	.rule-default {
		color: var(--color-ink-muted);
	}

	.notice {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.card-actions {
		display: flex;
		justify-content: flex-end;
		gap: var(--space-2);
	}

	.btn {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		padding: var(--space-2) var(--space-4);
		border: var(--border-width) solid transparent;
		border-radius: var(--radius-md);
		cursor: pointer;
	}

	.btn--accept {
		background: var(--color-primary);
		color: var(--color-on-primary);
	}

	.btn--accept:hover {
		background: var(--color-primary-hover);
	}

	.btn--reject {
		background: transparent;
		color: var(--color-ink);
		border-color: var(--color-hairline);
	}

	.btn--reject:hover {
		background: var(--color-sunken);
	}

	.btn--link {
		background: transparent;
		color: var(--color-link);
		padding: var(--space-1) var(--space-2);
	}
	.runs {
		margin: 0 0 var(--space-3);
		padding: var(--space-2) var(--space-3);
		border: var(--border-width) solid var(--color-warn, var(--color-err));
		border-radius: var(--radius-sm);
	}

	.runs-head {
		margin: 0;
		font-weight: 600;
		color: var(--color-warn, var(--color-err));
	}

	.runs-command {
		display: block;
		margin: var(--space-1) 0;
		white-space: pre-wrap;
		word-break: break-all;
		font-family: var(--font-mono);
	}

	.runs-when {
		margin: 0;
		font-size: var(--text-sm);
	}
</style>
