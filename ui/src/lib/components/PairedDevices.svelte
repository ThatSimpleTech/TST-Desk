<script lang="ts">
	// Paired phones (TD-5014). Presentational over settings.remoteDevices,
	// which only setup_state fills. Remove asks first, because the phone has
	// to pair again afterwards. A phone viewing this list cannot change it:
	// the daemon only takes pair/remove from the computer itself. The paired
	// date sits next to "last seen" so two phones with one name differ.
	// TD-5441: each row says whether the device holds full trust; the
	// computer gives it through a disclosure and takes it away in one press.
	import { onMount } from 'svelte';
	import { settings, setDeviceTrust } from '../settings.svelte.js';
	import { refreshRemoteDevices, removeRemoteDevice } from '../pair-device.svelte.js';
	import { pairedWords, relativeWords } from '../pairing';
	import { canHoldFullTrust, fullTrustWords } from '../device-trust';
	import DeviceTrustDialog from './DeviceTrustDialog.svelte';
	import { question } from '../looks/into-view.svelte.js';
	import type { RemoteDeviceSummary } from '../protocol';

	let { canManage }: { canManage: boolean } = $props();

	let confirming = $state<string | null>(null);
	// TD-5279: removing a phone does not undo what it changed. The review
	// lists the MCP servers it added and offers to take them with it.
	let alsoRemove = $state(false);
	let trusting = $state<RemoteDeviceSummary | null>(null);
	let now = $state(Date.now());

	// The daemon pushes presence from here on; this is the first read.
	onMount(refreshRemoteDevices);

	// "5 minutes ago" goes stale while Settings stays open.
	$effect(() => {
		const id = setInterval(() => (now = Date.now()), 30_000);
		return () => clearInterval(id);
	});

	function seen(device: RemoteDeviceSummary): string {
		if (device.connected) return 'Connected now';
		if (device.last_seen === null) return 'Not connected yet';
		return `Last seen ${relativeWords(device.last_seen, now)}`;
	}

	function added(device: RemoteDeviceSummary): string[] {
		return device.mcp_servers_added ?? [];
	}

	function ask(device: RemoteDeviceSummary): void {
		alsoRemove = false;
		confirming = device.id;
	}

	function remove(device: RemoteDeviceSummary): void {
		removeRemoteDevice(device.id, alsoRemove && added(device).length > 0);
		confirming = null;
	}
</script>

{#if settings.deviceTrustNewer}
	<p class="empty" data-part="settings-empty" role="status">
		Full trust was saved by a newer TST Desk, so no device holds it here and none can be given
		it. Update TST Desk to use it.
	</p>
{/if}
{#if settings.remoteDevices.length === 0}
	<p class="empty" data-part="settings-empty">No phones paired yet.</p>
{:else}
	<ul class="devices" data-part="settings-devices list" aria-label="Paired phones">
		{#each settings.remoteDevices as device (device.id)}
			<li class="device" data-part="settings-device row">
				<span
					class="dot"
					data-part="settings-dot dot"
					class:dot--on={device.connected}
					data-state={device.connected ? 'on' : undefined}
					role="img"
					aria-label={device.connected ? 'Connected' : 'Not connected'}
				></span>
				<span class="who" data-part="settings-who">
					<span class="name" data-part="settings-name">{device.name}</span>
					{#if device.kind === 'machine'}
						<!-- TD-5015: another computer that paired with this one. -->
						<span class="seen" data-part="settings-seen">A computer, not a phone</span>
					{/if}
					<span class="seen" data-part="settings-seen">{seen(device)}</span>
					<span class="seen" data-part="settings-seen">{pairedWords(device.paired_at, now)}</span>
					{#if device.full_trust}
						<span class="trust" data-part="settings-trust">{fullTrustWords(device)}</span>
					{/if}
				</span>
				{#if canManage && canHoldFullTrust(device) && confirming !== device.id}
					{#if device.full_trust}
						<button
							class="choice"
							data-part="settings-button button"
							type="button"
							aria-label={`Remove full trust from ${device.name}`}
							onclick={() => setDeviceTrust(device.id, false)}>Remove full trust</button
						>
					{:else if !settings.deviceTrustNewer}
						<button
							class="choice"
							data-part="settings-button button"
							type="button"
							aria-label={`Give ${device.name} full trust`}
							onclick={() => (trusting = device)}>Full trust…</button
						>
					{/if}
				{/if}
				{#if canManage}
					{#if confirming === device.id}
						<span class="confirm" data-part="settings-confirm" {@attach question}>
							<span class="confirm-text" data-part="settings-confirm-text">It will need to pair again.</span>
							{#if added(device).length > 0}
								<span class="confirm-text review" data-part="settings-confirm-text">
									This phone added or changed MCP servers that stay after it is removed:
									{added(device).join(', ')}.
								</span>
								<label class="confirm-text also" data-part="settings-confirm-text">
									<input data-part="checkbox" type="checkbox" bind:checked={alsoRemove} />
									Also remove these servers
								</label>
							{/if}
							<button class="choice choice--danger" data-part="settings-button button button-danger" type="button" onclick={() => remove(device)}
								>Remove</button
							>
							<button class="choice" data-part="settings-button button" data-autofocus type="button" onclick={() => (confirming = null)}>Keep</button>
						</span>
					{:else}
						<button
							class="choice"
							data-part="settings-button button"
							type="button"
							aria-label={`Remove ${device.name}`}
							onclick={() => ask(device)}>Remove</button
						>
					{/if}
				{/if}
			</li>
		{/each}
	</ul>
{/if}

{#if trusting !== null}
	<DeviceTrustDialog device={trusting} onclose={() => (trusting = null)} />
{/if}

<style>
	.empty {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: var(--space-3) 0 0;
	}

	.devices {
		list-style: none;
		margin: var(--space-3) 0 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.device {
		display: flex;
		align-items: center;
		gap: var(--space-3);
		padding: var(--space-2) var(--space-3);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-md);
	}

	.dot {
		flex: 0 0 auto;
		width: var(--dot-size);
		height: var(--dot-size);
		border-radius: var(--radius-dot);
		background: var(--color-ink-muted);
		opacity: 0.5;
	}

	.dot--on {
		background: var(--color-ok);
		opacity: 1;
	}

	.who {
		flex: 1 1 auto;
		min-width: 0;
		display: flex;
		flex-direction: column;
	}

	.name {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.seen {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.trust {
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-warn);
	}

	.confirm {
		display: inline-flex;
		flex-wrap: wrap;
		align-items: center;
		justify-content: flex-end;
		gap: var(--space-2);
	}

	.review,
	.also {
		flex: 1 1 100%;
		text-align: right;
	}

	.review {
		color: var(--color-warn);
	}

	.confirm-text {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.choice {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.choice--danger {
		color: var(--color-err);
		border-color: var(--color-err);
	}
</style>
