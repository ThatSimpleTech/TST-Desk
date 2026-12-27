<script lang="ts">
	// "Give <device> full trust?" (TD-5441). On the computer only: the daemon
	// takes the grant from nowhere else. It names every act full trust opens
	// before anything is sent; taking it away needs no dialog, because that
	// only narrows.
	import { modal } from '../modal';
	import { setDeviceTrust } from '../settings.svelte.js';
	import { FULL_TRUST_ACTS, fullTrustCopy } from '../device-trust';
	import type { RemoteDeviceSummary } from '../protocol';
	import { look } from '../looks/store.svelte.js';

	let { device, onclose }: { device: RemoteDeviceSummary; onclose: () => void } = $props();

	let copy = $derived(fullTrustCopy(device.name));

	function give(): void {
		setDeviceTrust(device.id, true);
		onclose();
	}

	function onKeydown(event: KeyboardEvent): void {
		if (event.key !== 'Escape') return;
		event.stopPropagation();
		onclose();
	}
</script>

<div
	class="overlay"
	data-part="device-trust-overlay overlay"
	role="dialog"
	tabindex="-1"
	aria-modal="true"
	aria-label={copy.title}
	onkeydown={onKeydown}
	use:modal={{ onclose }}
>
	<div class="card" data-part="device-trust dialog">
		<h2 class="title" data-part="device-trust-title dialog-title title">{copy.title}</h2>
		<p class="body" data-part="device-trust-body">{copy.lead}</p>
		<ul class="points notes" data-part="device-trust-points list">
			{#each copy.points as point (point)}
				<li>{point}</li>
			{/each}
		</ul>
		<details class="acts-fold" data-part="device-trust-acts-fold fold">
			<summary class="acts-summary" data-part="device-trust-acts-summary fold-summary">All permitted actions ({FULL_TRUST_ACTS.length})</summary>
			<!-- In Retro the list scrolls in a box of its own, so the keys must reach it. -->
			<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
			<ul class="points" data-part="device-trust-points list" aria-label="What full trust allows" tabindex={look.current === 'retro' ? 0 : undefined}>
				{#each FULL_TRUST_ACTS as act (act.key)}
					<li>{act.words}</li>
				{/each}
			</ul>
		</details>
		<p class="body" data-part="device-trust-body">{copy.advice}</p>
		<div class="actions" data-part="device-trust-actions actions dialog-actions">
			<!-- svelte-ignore a11y_autofocus -->
			<button class="btn btn--primary" data-part="device-trust-button button button-primary" type="button" autofocus onclick={onclose}>Keep as is</button>
			<button class="btn btn--danger" data-part="device-trust-button button button-danger" type="button" onclick={give}>Give full trust</button>
		</div>
	</div>
</div>

<style>
	.overlay {
		position: fixed;
		inset: var(--notice-clear) 0 var(--stop-clear);
		z-index: var(--z-modal);
		display: grid;
		place-items: center;
		background: var(--color-scrim);
	}

	.card {
		width: min(32rem, 92vw);
		max-height: 90vh;
		overflow-y: auto;
		background: var(--color-lifted);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-lg);
		box-shadow: var(--shadow-lg);
		padding: var(--space-5);
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
	}

	.title {
		margin: 0;
		font-size: var(--text-lg);
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
	}

	.body,
	.points {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink);
		line-height: 1.5;
	}

	.points {
		padding-left: var(--space-5);
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
	}

	.notes {
		color: var(--color-ink-secondary);
	}

	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
		justify-content: flex-end;
		margin-top: var(--space-2);
	}

	.btn {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		padding: var(--space-2) var(--space-3);
		border-radius: var(--radius-md);
		border: 1px solid var(--color-hairline);
		background: transparent;
		color: var(--color-ink);
		cursor: pointer;
	}

	.btn--primary {
		background: var(--color-primary);
		border-color: var(--color-primary);
		color: var(--color-on-primary);
	}

	.btn--primary:hover {
		background: var(--color-primary-hover);
	}

	.btn--danger {
		color: var(--color-err);
		border-color: var(--color-err);
	}

	.acts-fold {
		font-size: var(--text-xs);
	}

	.acts-summary {
		color: var(--color-ink-secondary);
		cursor: pointer;
		margin-bottom: var(--space-2);
	}
</style>
