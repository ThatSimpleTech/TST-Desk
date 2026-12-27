<script lang="ts">
	// UPGRADE-02 (TD-5399): shown only while the data folder belongs to a
	// newer TST Desk. The size and free space come from the daemon before the
	// person confirms; nothing changes until the copy is verified.
	import { confirmBackup, dataBackup, formatBytes, planBackup } from '../data-backup.svelte';
	import SheetGroup from './SheetGroup.svelte';

	let plan = $derived(dataBackup.plan);
	let result = $derived(dataBackup.result);
</script>

{#if dataBackup.writtenBy}
	<SheetGroup>
	<section class="backup" data-part="settings-backup group-rows" aria-label="Continue with a backup">
		<p class="title" data-part="settings-title title group-title">Continue with this version</p>
		<p class="hint" data-part="settings-hint hint">
			Your data was written by TST Desk {dataBackup.writtenBy}, so this version only reads it. To keep
			working here instead of updating, TST Desk first copies the whole data folder (chats, logs and
			settings) next to it, checks the copy, and only then lets this version change the folder. See
			<code>docs/upgrade-rollback.md</code> to go back.
		</p>
		{#if result?.ok}
			<p class="done" data-part="settings-done success" role="status">
				Backed up {result.files.toLocaleString()} files ({formatBytes(result.size_bytes)}) to
				<code>{result.target}</code>. Restart TST Desk to carry on.
			</p>
		{:else}
			{#if result && !result.ok}
				<p class="error" data-part="settings-error error" role="alert">{result.error}</p>
			{/if}
			{#if dataBackup.error}
				<p class="error" data-part="settings-error error" role="alert">{dataBackup.error}</p>
			{/if}
			{#if plan}
				<p class="hint" data-part="settings-hint hint">
					The copy is {formatBytes(plan.size_bytes)} in {plan.files.toLocaleString()} files, to
					<code>{plan.target}</code>. {formatBytes(plan.free_bytes)} is free there.
				</p>
				{#if plan.enough_space}
					<button class="btn" data-part="settings-button button" type="button" disabled={dataBackup.busy} onclick={confirmBackup}
						>{dataBackup.busy ? 'Copying…' : `Back up ${formatBytes(plan.size_bytes)} and continue`}</button
					>
				{:else}
					<p class="error" data-part="settings-error error" role="alert">Not enough free space for the copy; nothing was changed.</p>
				{/if}
			{:else}
				<button class="btn" data-part="settings-button button" type="button" onclick={planBackup}>Continue with a backup…</button>
			{/if}
		{/if}
	</section>
	</SheetGroup>
{/if}

<style>
	.backup {
		margin-top: var(--space-6);
		padding-top: var(--space-4);
		border-top: var(--border-width) solid var(--color-hairline);
	}
	.title {
		font-weight: var(--weight-medium);
	}
	.hint {
		color: var(--color-ink-secondary);
		margin: var(--space-2) 0;
	}
	.error {
		color: var(--color-err);
		margin: var(--space-2) 0;
	}
	.done {
		margin: var(--space-2) 0;
	}
</style>
