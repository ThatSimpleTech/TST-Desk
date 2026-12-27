<script lang="ts">
	import { modal } from '../modal';
	// "What paired phones may change" (TD-5279). On the computer only: the
	// daemon takes the switch from nowhere else, and this block is not
	// rendered on a phone. Turning one on goes through its disclosure first;
	// turning it off is one press, because that only narrows.
	import { settings, setPhonePermission } from '../settings.svelte.js';
	import {
		ONE_HOUR_SECONDS,
		PHONE_PERMISSIONS,
		isGranted,
		stateWords,
		type PhonePermissionCopy,
	} from '../phone-permissions';

	let asking = $state<PhonePermissionCopy | null>(null);
	let now = $state(Date.now());

	// A timed grant runs out while Settings stays open.
	$effect(() => {
		const id = setInterval(() => (now = Date.now()), 15_000);
		return () => clearInterval(id);
	});

	function turnOn(expiresInSeconds: number | null): void {
		if (asking === null) return;
		setPhonePermission(asking.capability, true, expiresInSeconds);
		asking = null;
	}

	function onKeydown(event: KeyboardEvent): void {
		if (event.key !== 'Escape') return;
		event.stopPropagation();
		asking = null;
	}
</script>

<div class="block" data-part="settings-block settings-permissions group-rows">
	<p class="heading" data-part="settings-title title group-title">Paired phone permissions</p>
	<p class="note" data-part="settings-note notice">Phones cannot enable these themselves.</p>
	{#if settings.remoteDevices.some((d) => d.full_trust === true)}
		<p class="note" data-part="settings-note notice">Full-trust devices already have all of these.</p>
	{/if}
	{#if settings.phonePermissionsNewer}
		<p class="note" data-part="settings-note notice" role="status">
			These were saved by a newer TST Desk, so every one reads as off here and none can be
			changed. Update TST Desk to use them.
		</p>
	{/if}
	<ul class="list" data-part="settings-list list" aria-label="Phone permissions">
		{#each PHONE_PERMISSIONS as permission (permission.capability)}
			{@const on = isGranted(settings.phonePermissions, permission.capability, now)}
			<li class="row" data-part="settings-row row">
				<span class="what" data-part="settings-what">
					<span class="name" data-part="settings-name">{permission.title}</span>
					<span class="state" data-part="settings-state" class:state--on={on} data-state={on ? 'on' : undefined}
						>{stateWords(settings.phonePermissions, permission.capability, now)}</span
					>
				</span>
				{#if on}
					<button
						class="choice"
						data-part="settings-button button"
						type="button"
						aria-label={`Turn off: ${permission.title}`}
						onclick={() => setPhonePermission(permission.capability, false, null)}
						>Turn off</button
					>
				{:else}
					<button
						class="choice"
						data-part="settings-button button"
						type="button"
						aria-label={`Turn on: ${permission.title}`}
						onclick={() => (asking = permission)}>Turn on…</button
					>
				{/if}
			</li>
		{/each}
	</ul>
</div>

{#if asking !== null}
	<div
		class="overlay"
		data-part="phone-permissions-overlay overlay"
		role="dialog"
		tabindex="-1"
		aria-modal="true"
		aria-label={asking.title}
		onkeydown={onKeydown}
		use:modal={{ onclose: () => (asking = null) }}
	>
		<div class="card" data-part="phone-permissions dialog">
			<h2 class="title" data-part="phone-permissions-title dialog-title title">{asking.title}</h2>
			<p class="body" data-part="settings-body">{asking.lead}</p>
			<ul class="points" data-part="settings-points list">
				{#each asking.points as point (point)}
					<li>{point}</li>
				{/each}
			</ul>
			<p class="body" data-part="settings-body">{asking.advice}</p>
			<div class="actions" data-part="settings-actions actions dialog-actions">
				<!-- svelte-ignore a11y_autofocus -->
				<button class="btn btn--primary" data-part="settings-button button button-primary" type="button" autofocus onclick={() => (asking = null)}
					>Keep off</button
				>
				<button class="btn" data-part="settings-button button" type="button" onclick={() => turnOn(ONE_HOUR_SECONDS)}
					>For 1 hour</button
				>
				<button class="btn btn--danger" data-part="settings-button button button-danger" type="button" onclick={() => turnOn(null)}
					>Turn on</button
				>
			</div>
		</div>
	</div>
{/if}

<style>
	.block {
		margin-top: var(--space-5);
	}

	.heading {
		margin: 0;
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
	}

	.note {
		margin: var(--space-1) 0 0;
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.list {
		list-style: none;
		margin: var(--space-3) 0 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.row {
		display: flex;
		align-items: center;
		gap: var(--space-3);
		padding: var(--space-2) var(--space-3);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-md);
	}

	.what {
		flex: 1 1 auto;
		min-width: 0;
		display: flex;
		flex-direction: column;
	}

	.name {
		font-size: var(--text-sm);
		color: var(--color-ink);
	}

	.state {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.state--on {
		color: var(--color-warn);
		font-weight: var(--weight-medium);
	}

	.choice {
		flex: 0 0 auto;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.overlay {
		position: fixed;
		inset: var(--notice-clear) 0 var(--stop-clear);
		z-index: var(--z-modal);
		display: grid;
		place-items: center;
		background: var(--color-scrim);
	}

	.card {
		width: min(30rem, 92vw);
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
</style>
