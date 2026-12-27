<script lang="ts">
	// Settings, Browser logins (TD-5472): import a password export, list the
	// saved logins, remove one. The daemon keeps them in the keychain and
	// sends sites and usernames only, so no password is ever on this page.
	// Only the computer may manage them; the daemon refuses a phone.
	import { onMount } from 'svelte';
	import ConfirmButton from './ConfirmButton.svelte';
	import {
		browserLogins,
		chooseExportFile,
		deleteExportFile,
		keepExportFile,
		loadBrowserLogins,
		removeBrowserLogin,
	} from '../browser-logins.svelte.js';
	import SheetGroup from './SheetGroup.svelte';

	let { canManage }: { canManage: boolean } = $props();

	onMount(() => {
		if (canManage) loadBrowserLogins();
	});

	function fileName(path: string): string {
		return path.split(/[\\/]/).pop() || path;
	}

	function plural(n: number, one: string): string {
		return `${n} ${one}${n === 1 ? '' : 's'}`;
	}
</script>

<section class="logins" data-part="settings-logins group-rows" aria-label="Browser logins">
	{#if !canManage}
		<p class="hint" data-part="settings-hint hint">Manage browser logins from Settings on the computer.</p>
	{:else}
		<p class="hint" data-part="settings-hint hint">
			The model can sign in with these in TST Desk's browser without ever seeing a password.
			Each one is kept in the system keychain.
		</p>
		<SheetGroup>
		<div class="row" data-part="settings-row group-rows">
			<p class="label" data-part="settings-title group-title">Import a password export</p>
			<button class="action" data-part="settings-action button" type="button" disabled={browserLogins.importing} onclick={chooseExportFile}
				>{browserLogins.importing ? 'Importing…' : 'Import…'}</button
			>
		</div>
		<p class="hint" data-part="settings-hint hint">A CSV file exported from Chrome, Apple Passwords, Firefox, Bitwarden or 1Password.</p>
		{#if browserLogins.result !== null}
			<p class="hint" data-part="settings-hint hint" role="status">
				Imported {plural(browserLogins.result.imported, 'login')}{browserLogins.result.skipped > 0
					? `, skipped ${plural(browserLogins.result.skipped, 'row')} with no address or password`
					: ''}.
			</p>
		{/if}
		{#if browserLogins.error !== null}
			<p class="error" data-part="settings-error error" role="alert">{browserLogins.error}</p>
		{/if}
		{#if browserLogins.exportPath !== null}
			<div class="offer" data-part="settings-offer" role="group" aria-label="Delete the export file">
				<p class="offer-text" data-part="settings-offer-text">
					Delete <span class="file" data-part="settings-file" title={browserLogins.exportPath}>{fileName(browserLogins.exportPath)}</span>
					now? It holds your passwords in plain text.
				</p>
				<button class="action action--danger" data-part="settings-action button button-danger" type="button" onclick={deleteExportFile}>Delete the file</button>
				<button class="action" data-part="settings-action button" type="button" onclick={keepExportFile}>Keep it</button>
			</div>
		{/if}
		{#if browserLogins.deleted !== null}
			<p
				class={browserLogins.deleted.ok ? 'hint' : 'error'}
				data-part={browserLogins.deleted.ok ? 'settings-hint hint' : 'settings-error error'}
				role="status"
			>
				{browserLogins.deleted.ok
					? 'The export file is deleted.'
					: `The export file wasn't deleted: ${browserLogins.deleted.error ?? 'no reason given'}.`}
			</p>
		{/if}
		</SheetGroup>

		<SheetGroup title="Saved logins">
		{#if browserLogins.loaded && browserLogins.logins.length === 0}
			<p class="empty" data-part="settings-empty">No saved logins yet.</p>
		{:else if browserLogins.logins.length > 0}
			<ul class="list" data-part="settings-list list" aria-label="Saved logins">
				{#each browserLogins.logins as login (`${login.site}\n${login.username}`)}
					<li class="login" data-part="settings-login row">
						<span class="site" data-part="settings-site" title={login.url}>{login.site}</span>
						<span class="user" data-part="settings-user">{login.username}</span>
						<ConfirmButton
							label="Remove"
							buttonClass="revoke"
							question={`Remove the saved login for ${login.username} on ${login.site}?`}
							ariaLabel={`Remove the login for ${login.username} on ${login.site}`}
							onconfirm={() => removeBrowserLogin(login)}
						/>
					</li>
				{/each}
			</ul>
		{/if}
		</SheetGroup>
	{/if}
</section>

<style>
	.logins {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.row {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
		margin-top: var(--space-2);
	}

	.label {
		margin: 0;
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
	}

	.hint,
	.empty,
	.error {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.error {
		color: var(--color-err);
	}

	.action {
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.action:hover:not(:disabled) {
		background: var(--color-sunken);
	}

	.action:disabled {
		color: var(--color-ink-muted);
		cursor: default;
	}

	.action--danger {
		border-color: var(--color-err);
		color: var(--color-err);
	}

	.offer {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: var(--space-2);
		padding: var(--space-3);
		border: var(--border-width) solid var(--color-warn);
		border-radius: var(--radius-md);
	}

	.offer-text {
		flex: 1 1 100%;
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink);
	}

	.file {
		font-family: var(--font-mono);
		overflow-wrap: anywhere;
	}

	.list {
		margin: var(--space-2) 0 0;
		padding: 0;
		list-style: none;
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.login {
		display: flex;
		align-items: center;
		gap: var(--space-3);
	}

	.site {
		flex: 1;
		min-width: 0;
		overflow-wrap: anywhere;
		font-size: var(--text-sm);
		color: var(--color-ink);
	}

	.user {
		min-width: 0;
		overflow-wrap: anywhere;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}
</style>
