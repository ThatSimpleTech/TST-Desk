<script lang="ts">
	// Charter column on the project home (TD-4002).
	//
	// Structured §12.4 fields. Save is a human-path client message —
	// never a tool, never a steering write. YAML preview is secondary.
	import {
		charterEmptyCopy,
		charterLedeCopy,
		charterShellMemory,
		limitCopy,
		networkDenyCopy,
		networkIsDeny,
		previewCharterYaml,
		shellMemoryCopy,
		startConfirmCopy,
	} from '../charter';
	import AlertChannelNote from './AlertChannelNote.svelte';
	import EmptyState from './EmptyState.svelte';
	import { intoView } from '../looks/into-view.svelte.js';
	import {
		addBoundaryListItem,
		addHostItem,
		addListItem,
		beginStart,
		cancelStart,
		charter,
		confirmStart,
		loadCharter,
		removeBoundaryListItem,
		removeHostItem,
		removeListItem,
		saveCharter,
		setBoundaryListItem,
		setCap,
		setHostItem,
		setListItem,
		setNetworkDeny,
		setNetworkHosts,
		setNotes,
		setObjective,
		setShellMemory,
		startCharter,
	} from '../charter.svelte.js';

	let { workspacePath }: { workspacePath: string } = $props();
	let creating = $state(false);

	startCharter();

	$effect(() => {
		loadCharter(workspacePath);
		creating = false;
	});

	let hosts = $derived(
		networkIsDeny(charter.draft.boundary.network) ? [""] : charter.draft.boundary.network,
	);
	let preview = $derived(previewCharterYaml(charter.draft, charter.notes));
</script>

<section class="col" data-part="charter-column" aria-label="Charter">
	<h2 class="section" data-part="charter-section section-label">Charter</h2>
	{#if !charter.present && !creating}
		<EmptyState align="start" body={charterEmptyCopy()} />
		<button class="create-btn" data-part="charter-create button" type="button" onclick={() => (creating = true)}>Create charter</button>
	{:else}
		<p class="lede" data-part="charter-lede hint">{charterLedeCopy()}</p>
		<form
		class="form"
		data-part="charter-form"
		data-state={charter.confirming ? 'signing' : undefined}
		onsubmit={(e) => {
			e.preventDefault();
			saveCharter();
		}}
	>
		<label class="field" data-part="charter-field form-field">
			<span class="lbl" data-part="charter-label field-label">Objective</span>
			<textarea
				data-part="field"
				aria-label="Objective"
				value={charter.draft.objective}
				oninput={(e) => setObjective(e.currentTarget.value)}
			></textarea>
		</label>
		<fieldset class="field" data-part="charter-field">
			<legend class="lbl" data-part="charter-label field-label">Definition of done</legend>
			{#each charter.draft.definition_of_done as item, i (i)}
				<div class="row" data-part="charter-row">
					<input
						data-part="field"
						type="text"
						aria-label={`Definition of done ${i + 1}`}
						value={item}
						oninput={(e) => setListItem('definition_of_done', i, e.currentTarget.value)}
					/>
					<button class="text-btn" data-part="charter-link link-button" type="button" onclick={() => removeListItem('definition_of_done', i)}
						>Remove</button
					>
				</div>
			{/each}
			<button class="text-btn" data-part="charter-link link-button" type="button" onclick={() => addListItem('definition_of_done')}
				>Add</button
			>
		</fieldset>
		<fieldset class="field" data-part="charter-field">
			<legend class="lbl" data-part="charter-label field-label">Source of truth</legend>
			{#each charter.draft.source_of_truth as item, i (i)}
				<div class="row" data-part="charter-row">
					<input
						data-part="field"
						type="text"
						aria-label={`Source of truth ${i + 1}`}
						placeholder="docs/spec.md"
						value={item}
						oninput={(e) => setListItem('source_of_truth', i, e.currentTarget.value)}
					/>
					<button class="text-btn" data-part="charter-link link-button" type="button" onclick={() => removeListItem('source_of_truth', i)}
						>Remove</button
					>
				</div>
			{/each}
			<button class="text-btn" data-part="charter-link link-button" type="button" onclick={() => addListItem('source_of_truth')}
				>Add</button
			>
		</fieldset>
		<fieldset class="field" data-part="charter-field">
			<legend class="lbl" data-part="charter-label field-label">Writable paths</legend>
			{#each charter.draft.boundary.writable_paths as item, i (i)}
				<div class="row" data-part="charter-row">
					<input
						data-part="field"
						type="text"
						aria-label={`Writable path ${i + 1}`}
						value={item}
						oninput={(e) => setBoundaryListItem('writable_paths', i, e.currentTarget.value)}
					/>
					<button
						class="text-btn"
						data-part="charter-link link-button"
						type="button"
						onclick={() => removeBoundaryListItem('writable_paths', i)}>Remove</button
					>
				</div>
			{/each}
			<button class="text-btn" data-part="charter-link link-button" type="button" onclick={() => addBoundaryListItem('writable_paths')}
				>Add</button
			>
		</fieldset>
		<fieldset class="field" data-part="charter-field">
			<legend class="lbl" data-part="charter-label field-label">Allowed commands</legend>
			{#each charter.draft.boundary.allowed_commands as item, i (i)}
				<div class="row" data-part="charter-row">
					<input
						data-part="field"
						type="text"
						aria-label={`Allowed command ${i + 1}`}
						value={item}
						oninput={(e) => setBoundaryListItem('allowed_commands', i, e.currentTarget.value)}
					/>
					<button
						class="text-btn"
						data-part="charter-link link-button"
						type="button"
						onclick={() => removeBoundaryListItem('allowed_commands', i)}>Remove</button
					>
				</div>
			{/each}
			<button class="text-btn" data-part="charter-link link-button" type="button" onclick={() => addBoundaryListItem('allowed_commands')}
				>Add</button
			>
		</fieldset>
		<fieldset class="field" data-part="charter-field">
			<legend class="lbl" data-part="charter-label field-label">Network</legend>
			<div class="row" data-part="charter-row">
				<label class="choice" data-part="charter-choice check-label">
					<input
						data-part="radio"
						type="radio"
						name="charter-network"
						checked={networkIsDeny(charter.draft.boundary.network)}
						onchange={() => setNetworkDeny()}
					/>
					deny
				</label>
				<label class="choice" data-part="charter-choice check-label">
					<input
						data-part="radio"
						type="radio"
						name="charter-network"
						checked={!networkIsDeny(charter.draft.boundary.network)}
						onchange={() => setNetworkHosts(hosts)}
					/>
					allowlist
				</label>
			</div>
			{#if !networkIsDeny(charter.draft.boundary.network)}
				{#each hosts as host, i (i)}
					<div class="row" data-part="charter-row">
						<input
							data-part="field"
							type="text"
							aria-label={`Allowed host ${i + 1}`}
							value={host}
							oninput={(e) => setHostItem(i, e.currentTarget.value)}
						/>
						<button class="text-btn" data-part="charter-link link-button" type="button" onclick={() => removeHostItem(i)}>Remove</button>
					</div>
				{/each}
				<button class="text-btn" data-part="charter-link link-button" type="button" onclick={() => addHostItem()}>Add host</button>
			{:else}
				<p data-part="charter-network-note hint">{networkDenyCopy()}</p>
			{/if}
		</fieldset>
		<fieldset class="field caps" data-part="charter-field">
			<legend class="lbl" data-part="charter-label field-label">Caps</legend>
			<label class="cap" data-part="charter-cap check-label">
				<span class="lbl" data-part="charter-label field-label">Spend (USD)</span>
				<input
					data-part="field"
					type="number"
					min="0"
					step="0.01"
					aria-label="Spend cap in USD"
					value={charter.draft.caps.spend_usd}
					oninput={(e) => setCap('spend_usd', e.currentTarget.valueAsNumber)}
				/>
			</label>
			<label class="cap" data-part="charter-cap check-label">
				<span class="lbl" data-part="charter-label field-label">Wall clock (hours)</span>
				<input
					data-part="field"
					type="number"
					min="0"
					step="0.1"
					aria-label="Wall clock hours"
					value={charter.draft.caps.wall_clock_hours}
					oninput={(e) => setCap('wall_clock_hours', e.currentTarget.valueAsNumber)}
				/>
			</label>
			<label class="cap" data-part="charter-cap check-label">
				<span class="lbl" data-part="charter-label field-label">Max iterations</span>
				<input
					data-part="field"
					type="number"
					min="1"
					step="1"
					aria-label="Max iterations"
					value={charter.draft.caps.max_iterations}
					oninput={(e) => setCap('max_iterations', e.currentTarget.valueAsNumber)}
				/>
			</label>
			<label class="cap" data-part="charter-cap check-label">
				<span class="lbl" data-part="charter-label field-label">Shell memory (MB)</span>
				<input
					data-part="field"
					type="number"
					min="64"
					step="1"
					placeholder="unset"
					title="Unset: the workspace's caps.shell_memory_mb, else half of RAM"
					aria-label="Shell memory cap in MB"
					value={charterShellMemory(charter.draft.caps) ?? ''}
					oninput={(e) => setShellMemory(e.currentTarget.valueAsNumber)}
				/>
			</label>
		</fieldset>
		<fieldset class="field" data-part="charter-field">
			<legend class="lbl" data-part="charter-label field-label">Stop conditions</legend>
			{#each charter.draft.stop_conditions as item, i (i)}
				<div class="row" data-part="charter-row">
					<input
						data-part="field"
						type="text"
						aria-label={`Stop condition ${i + 1}`}
						value={item}
						oninput={(e) => setListItem('stop_conditions', i, e.currentTarget.value)}
					/>
					<button class="text-btn" data-part="charter-link link-button" type="button" onclick={() => removeListItem('stop_conditions', i)}
						>Remove</button
					>
				</div>
			{/each}
			<button class="text-btn" data-part="charter-link link-button" type="button" onclick={() => addListItem('stop_conditions')}
				>Add</button
			>
		</fieldset>
		<label class="field" data-part="charter-field form-field">
			<span class="lbl" data-part="charter-label field-label">Notes</span>
			<textarea
				data-part="field"
				aria-label="Charter notes"
				value={charter.notes}
				oninput={(e) => setNotes(e.currentTarget.value)}
			></textarea>
		</label>
		<details class="preview" data-part="charter-preview fold">
			<summary data-part="fold-summary">YAML preview</summary>
			<pre>{preview}</pre>
		</details>
		<div class="actions" data-part="charter-actions actions">
			<button class="save" data-part="charter-save button button-primary" type="submit" disabled={charter.saving}>Save charter</button>
			<button
				class="start"
				data-part="charter-start button button-primary"
				type="button"
				disabled={charter.starting}
				onclick={() => beginStart()}>Start</button
			>
		</div>
		<AlertChannelNote />
		{#if charter.confirming}
			<div class="confirm" data-part="charter-confirm" role="dialog" aria-label="Sign and start" {@attach intoView}>
				<p class="confirm-lede" data-part="charter-confirm-lede">{startConfirmCopy()}</p>
				<dl class="wall" data-part="charter-wall pairs">
					<dt>Writable paths</dt>
					<dd>{charter.draft.boundary.writable_paths.join(", ") || "—"}</dd>
					<dt>Allowed commands</dt>
					<dd>{charter.draft.boundary.allowed_commands.join(", ") || "—"}</dd>
					<dt>Network</dt>
					<dd
						>{networkIsDeny(charter.draft.boundary.network)
							? "deny"
							: charter.draft.boundary.network.join(", ")}</dd
					>
					<dt>Spend cap</dt>
					<dd>{limitCopy(charter.draft.caps.spend_usd, "$")}</dd>
					<dt>Wall clock</dt>
					<dd>{limitCopy(charter.draft.caps.wall_clock_hours, "", " hours")}</dd>
					<dt>Max iterations</dt>
					<dd>{limitCopy(charter.draft.caps.max_iterations)}</dd>
					<dt>Shell memory</dt>
					<dd>{shellMemoryCopy(charter.draft.caps)}</dd>
				</dl>
				<div class="actions" data-part="charter-actions actions">
					<button class="start" data-part="charter-start button button-primary" type="button" disabled={charter.starting} onclick={() => confirmStart()}
						>Sign and start</button
					>
					<button class="text-btn" data-part="charter-link link-button" type="button" onclick={() => cancelStart()}>Cancel</button>
				</div>
			</div>
		{/if}
		{#if charter.ready}
			<p class="ready" data-part="charter-ready">Charter signed. The run is live.</p>
		{/if}
		{#if charter.error !== null}
			<p class="err" data-part="charter-error error">{charter.error}</p>
		{/if}
	</form>
	{/if}
</section>

<style>
	.col {
		min-width: 0;
	}

	.section {
		margin: 0;
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		font-weight: var(--weight-semibold);
		letter-spacing: var(--label-tracking);
		text-transform: var(--label-case);
		color: var(--color-ink-muted);
	}

	.lede,
	.form {
		margin-top: var(--space-3);
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
	}

	.field {
		margin: 0;
		padding: 0;
		border: none;
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
	}

	.lbl {
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-ink-secondary);
	}

	.row,
	.caps {
		display: flex;
		gap: var(--space-2);
		align-items: center;
	}

	.caps {
		flex-wrap: wrap;
	}

	.cap {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		min-width: 6rem;
	}

	input,
	textarea {
		width: 100%;
		box-sizing: border-box;
		padding: var(--space-2) var(--space-3);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-sunken);
		color: var(--color-ink);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
	}

	textarea {
		min-height: 4rem;
		font-family: var(--font-mono);
		resize: vertical;
	}

	.choice {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		font-size: var(--text-sm);
		color: var(--color-ink);
	}

	.text-btn {
		border: none;
		background: transparent;
		color: var(--color-link);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		cursor: pointer;
		padding: var(--space-1);
		flex-shrink: 0;
	}

	.actions {
		display: flex;
		gap: var(--space-2);
		align-items: center;
	}

	.save,
	.start {
		border: none;
		background: var(--color-primary);
		color: var(--color-on-primary);
		border-radius: var(--radius-md);
		padding: var(--space-2) var(--space-3);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		cursor: pointer;
	}

	.save:disabled,
	.start:disabled {
		background: var(--color-ink-muted);
		cursor: default;
	}

	.confirm {
		padding: var(--space-3);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-sunken);
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.confirm-lede,
	.ready {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink);
	}

	.create-btn {
		margin-top: var(--space-3);
		border: var(--border-width) solid var(--color-hairline);
		background: var(--color-lifted);
		color: var(--color-ink);
		border-radius: var(--radius-md);
		padding: var(--space-1) var(--space-3);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		cursor: pointer;
	}

	.create-btn:hover {
		background: var(--color-sunken);
	}

	.wall {
		margin: 0;
		display: grid;
		grid-template-columns: auto 1fr;
		gap: var(--space-1) var(--space-3);
		font-size: var(--text-xs);
	}

	.wall dt {
		color: var(--color-ink-secondary);
		font-weight: var(--weight-medium);
	}

	.wall dd {
		margin: 0;
		color: var(--color-ink);
	}

	.preview {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.preview pre {
		margin: var(--space-2) 0 0;
		padding: var(--space-2) var(--space-3);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-sunken);
		overflow-x: auto;
		font-family: var(--font-mono);
		color: var(--color-ink);
	}

	.err { margin: 0; font-size: var(--text-xs); color: var(--color-err); }
</style>
