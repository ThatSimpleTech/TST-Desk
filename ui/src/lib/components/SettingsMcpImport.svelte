<script lang="ts">
	// "Paste JSON" on the MCP page (TD-5253): the block from a server's
	// README becomes server entries, with tokens in the keychain. Nothing is
	// saved or started until Import is pressed, and the exact command each
	// server would run is on screen first.
	import { onMount } from 'svelte';
	import { settings } from '../settings.svelte.js';
	import {
		canImport,
		isStale,
		mcpImport,
		previewImport,
		rowProblem,
		runImport,
		startMcpImport,
		takenIds,
	} from '../mcp-import.svelte.js';
	import { isManaged, managedNote } from '../managed';
	import ManagedNote from './ManagedNote.svelte';

	onMount(startMcpImport);

	let open = $state(false);
	let listed = $derived(settings.mcpServers.map((server) => server.id));
	let stale = $derived(isStale());
	// TD-5419: an import writes the whole server list, which any pinned server holds.
	let managed = $derived(isManaged(settings.managed, 'mcp.servers'));
</script>

<div class="import" data-part="settings-import group-rows">
	<button class="btn" data-part="settings-button button" type="button" aria-expanded={open} onclick={() => (open = !open)}
		>Paste JSON</button
	>
	{#if mcpImport.done}
		<p class="hint" data-part="settings-hint hint" role="status">{mcpImport.done}</p>
	{/if}
	{#if open}
		<p class="hint" data-part="settings-hint hint">
			Paste the block from a server's README (an mcpServers list). You will see what each
			server would run before anything is saved. Tokens go to the keychain, not to config.yaml.
		</p>
		<textarea
			class="text"
			data-part="settings-text field"
			rows="6"
			spellcheck="false"
			autocomplete="off"
			aria-label="MCP server JSON"
			bind:value={mcpImport.text}
		></textarea>
		<div class="actions" data-part="settings-actions actions">
			<button
				class="btn"
				data-part="settings-button button"
				type="button"
				disabled={mcpImport.busy || mcpImport.text.trim() === ''}
				onclick={previewImport}>Preview</button
			>
		</div>
		{#if mcpImport.error}
			<p class="error" data-part="settings-error error" role="alert">{mcpImport.error}</p>
		{/if}
		{#if stale}
			<p class="hint" data-part="settings-hint hint">The text changed. Preview it again before importing.</p>
		{/if}
		{#each mcpImport.rows as row (row.server.source_name)}
			{@const problem = rowProblem(row, takenIds(row, mcpImport.rows, listed))}
			<div class="server" data-part="settings-server" class:server--off={!row.chosen} data-state={!row.chosen ? 'off' : undefined}>
				<label class="pick" data-part="settings-pick check-label">
					<input
						data-part="checkbox"
						type="checkbox"
						bind:checked={row.chosen}
						disabled={row.server.refused !== ''}
						aria-label={`Import ${row.server.source_name}`}
					/>
					<span class="name" data-part="settings-name">{row.server.source_name}</span>
				</label>
				{#if row.server.refused}
					<p class="error" data-part="settings-error error">Cannot be imported: {row.server.refused}.</p>
				{:else}
					<label class="field" data-part="settings-field form-field">
						<span class="field-name" data-part="settings-field-name field-label">Id</span>
						<input class="input" data-part="settings-input field" type="text" bind:value={row.id} aria-label={`Id for ${row.server.source_name}`} />
					</label>
					<p class="runs" data-part="settings-runs">
						{#if row.server.transport === 'stdio'}
							Runs: <code>{row.server.command.join(' ')}</code>
						{:else}
							Connects to: <code>{row.server.url}</code>
						{/if}
					</p>
					{#each row.server.notes as note (note)}
						<p class="note" data-part="settings-note notice">{note}</p>
					{/each}
					{#if row.server.off_box}
						<label class="pick" data-part="settings-pick check-label">
							<input
								data-part="checkbox"
								type="checkbox"
								bind:checked={row.allowRemote}
								aria-label={`Allow connecting to ${row.server.url}`}
							/>
							<span>Allow connecting to this server on another machine</span>
						</label>
					{/if}
					{#each row.server.values as value (value.name)}
						{#if value.disposition === 'needs_input'}
							<label class="field" data-part="settings-field form-field">
								<span class="field-name" data-part="settings-field-name field-label">{value.name}</span>
								<input
									class="input"
									data-part="settings-input field"
									type="password"
									autocomplete="off"
									aria-label={`Value for ${value.name}`}
									bind:value={row.inputs[value.name]}
								/>
								<span class="note" data-part="settings-note">{value.reason} It goes to the keychain.</span>
							</label>
						{:else}
							<p class="value" data-part="settings-value">
								{value.name} ·
								{value.disposition === 'keychain' ? 'goes to the keychain' : 'written to config.yaml'}
							</p>
						{/if}
					{/each}
					{#if row.server.not_imported.length > 0}
						<p class="note" data-part="settings-note notice">Not imported: {row.server.not_imported.join(', ')}.</p>
					{/if}
					{#if row.chosen && problem}
						<p class="error" data-part="settings-error error">{problem}</p>
					{/if}
				{/if}
			</div>
		{/each}
		{#if mcpImport.rows.length > 0}
			{#if managed}<ManagedNote text={managedNote(settings.managed)} />{/if}
			<div class="actions" data-part="settings-actions actions">
				<button
					class="btn btn--on"
					data-part="settings-button button button-primary"
					type="button"
					disabled={managed || mcpImport.busy || !canImport(mcpImport.rows, listed, stale)}
					onclick={() => runImport(listed)}>Import</button
				>
			</div>
		{/if}
	{/if}
</div>

<style>
	.import {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		margin-top: var(--space-4);
		align-items: flex-start;
	}

	.hint,
	.note,
	.value,
	.runs {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.note {
		font-size: var(--text-xs);
	}

	.runs code {
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		color: var(--color-ink);
		overflow-wrap: anywhere;
	}

	.error {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-err);
	}

	.text {
		width: 100%;
		box-sizing: border-box;
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		color: var(--color-ink);
		background: var(--color-lifted);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-md);
		padding: var(--space-2);
	}

	.server {
		width: 100%;
		box-sizing: border-box;
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		padding: var(--space-2) var(--space-3);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-md);
	}

	.server--off {
		opacity: 0.7;
	}

	.pick {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		font-size: var(--text-sm);
		color: var(--color-ink);
	}

	.name {
		font-weight: var(--weight-medium);
	}

	.field {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
	}

	.field-name {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.input {
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-lifted);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-md);
		padding: var(--space-1) var(--space-2);
	}

	.actions {
		display: flex;
		gap: var(--space-2);
	}

	.btn {
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-md);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.btn:disabled {
		opacity: 0.5;
		cursor: default;
	}

	.btn--on {
		background: var(--color-primary);
		border-color: var(--color-primary);
		color: var(--color-on-primary);
	}
</style>
