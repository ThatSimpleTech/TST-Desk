<script lang="ts">
	import ConfirmButton from './ConfirmButton.svelte';
	// Named API keys (TD-1717). Presence and given names only — the secret
	// never enters the settings store. Test shows its verdict on the row it
	// was pressed on (TD-5200). What was typed stays until the computer has
	// it, and a refusal is explained beside the field (TD-5537).
	import {
		settings,
		storeNamedKey,
		createNamedSource,
		renameCredential,
		saveCredentialHost,
		deleteNamedKey,
	} from "../settings.svelte.js";
	import { keyTests, testKey } from "../key-tests.svelte.js";
	import { onDestroy } from "svelte";
	import { refusedAttrs } from "../field-error";
	import { awaitAnswer, clearRefusal, forgetForms, refusalOf } from "../form-refusals.svelte.js";
	import FieldError from "./FieldError.svelte";
	import KeyTestResult from "./KeyTestResult.svelte";
	import ManagedNote from "./ManagedNote.svelte";
	import { isManaged, managedNote } from "../managed";
	import SheetGroup from "./SheetGroup.svelte";

	const uid = $props.id();
	const adding = $derived(refusalOf("keys"));
	onDestroy(() => forgetForms("keys"));

	let newName = $state("");
	let newKey = $state("");
	let newHost = $state("");
	let drafts = $state<Record<string, string>>({});
	let hostDrafts = $state<Record<string, string>>({});
	let keyDrafts = $state<Record<string, string>>({});

	function addSource(): void {
		const name = newName.trim();
		if (name === "") return;
		const withKey = newKey.trim() !== "";
		const sent = withKey
			? storeNamedKey(newName, newKey, undefined, newHost)
			: createNamedSource(newName, newHost);
		awaitAnswer(sent, {
			form: "keys",
			kind: withKey ? "set_api_key" : "set_credential",
			fields: ["name", "api_key", "base_url"],
			landed: () => settings.credentials.some((c) => c.name === name && (!withKey || c.stored)),
			saved: () => {
				newName = "";
				newKey = "";
				newHost = "";
			},
		});
	}

	function saveRowKey(id: string, name: string): void {
		const key = (keyDrafts[id] ?? "").trim();
		if (key === "") return;
		awaitAnswer(storeNamedKey(name, key, id), {
			form: `keys:${id}`,
			kind: "set_api_key",
			fields: ["name", "api_key"],
			landed: () => stored(id)?.stored === true,
			saved: () => (keyDrafts[id] = ""),
		});
	}

	function stored(id: string): (typeof settings.credentials)[number] | undefined {
		return settings.credentials.find((c) => c.id === id);
	}

	function commitName(id: string): void {
		const next = (drafts[id] ?? "").trim();
		if (next === "" || next === stored(id)?.name) {
			clearRefusal(`keys:${id}`);
			return;
		}
		awaitAnswer(renameCredential(id, next), {
			form: `keys:${id}`,
			kind: "set_credential",
			fields: ["name"],
			landed: () => stored(id)?.name === next,
			saved: () => delete drafts[id],
		});
	}

	function hostValue(id: string, stored: string | null | undefined): string {
		return hostDrafts[id] ?? stored ?? "";
	}

	function commitHost(id: string, name: string): void {
		const current = (stored(id)?.base_url ?? "").trim();
		const next = (hostDrafts[id] ?? current).trim();
		if (next === current) {
			clearRefusal(`keys:${id}`);
			return;
		}
		awaitAnswer(saveCredentialHost(id, name, next), {
			form: `keys:${id}`,
			kind: "set_credential",
			fields: ["name", "base_url"],
			landed: () => (stored(id)?.base_url ?? "") === next,
			saved: () => delete hostDrafts[id],
		});
	}

	// TD-5419: a pinned key row is read-only; Test still runs, it writes nothing.
	function managed(id: string): boolean {
		return isManaged(settings.managed, `credentials.${id}`);
	}
	// A new source writes the credentials section, which any pinned key holds.
	const addManaged = $derived(isManaged(settings.managed, "credentials"));

	function testing(id: string): boolean {
		return keyTests[id]?.state === "testing";
	}

	/** What a stored key is for: bound tiers, plus the judgments connector.
	 *  Unbound remote tiers implicitly send the default ("openrouter") key —
	 *  mirror selectedCredential's rule so the implicit use is visible. */
	function usesFor(id: string): string {
		const tiers = ["brain", "worker", "validator"].filter((tier) => {
			const bound = settings.tierCredentials[tier];
			if (bound != null) return bound === id;
			return id === "openrouter" && !settings.tierLoopback[tier];
		});
		const uses = [...tiers];
		if (settings.judgmentsBackend === "typesafe" && settings.judgmentsTypesafeCredential === id) {
			uses.push("judgments");
		}
		return uses.length === 0 ? "Not in use" : `Used for: ${uses.join(", ")}`;
	}
</script>

{#if !settings.keyRequired}
	<p class="hint" data-part="settings-hint hint">
		The active preset runs on a local endpoint, so no key is sent unless a tier is bound to one
		below.
	</p>
{/if}

{#each settings.credentials as cred (cred.id)}
	{@const refused = refusalOf(`keys:${cred.id}`)}
	<SheetGroup title={cred.name}>
	<div class="row" data-part="settings-row group-rows">
		<label class="field" data-part="settings-field form-field">
			<span class="field-name" data-part="settings-field-name field-label">Name</span>
			<input
				class="input"
				data-part="settings-input field"
				type="text"
				{...refusedAttrs(`${uid}-${cred.id}-name`, refused.fields.name)}
				value={drafts[cred.id] ?? cred.name}
				disabled={managed(cred.id)}
				oninput={(e) => (drafts[cred.id] = e.currentTarget.value)}
				onblur={() => commitName(cred.id)}
			/>
		</label>
		<FieldError id="{uid}-{cred.id}-name" words={refused.fields.name} />
		<label class="field" data-part="settings-field form-field">
			<span class="field-name" data-part="settings-field-name field-label">Host</span>
			<input
				class="input"
				data-part="settings-input field"
				type="text"
				{...refusedAttrs(`${uid}-${cred.id}-host`, refused.fields.base_url)}
				value={hostValue(cred.id, cred.base_url)}
				placeholder="preset URL"
				disabled={managed(cred.id)}
				oninput={(e) => (hostDrafts[cred.id] = e.currentTarget.value)}
				onblur={() => commitHost(cred.id, drafts[cred.id] ?? cred.name)}
			/>
		</label>
		<FieldError id="{uid}-{cred.id}-host" words={refused.fields.base_url} />
		{#if !cred.stored}
			<label class="field" data-part="settings-field form-field">
				<span class="field-name" data-part="settings-field-name field-label">Key</span>
				<input
					class="input"
					data-part="settings-input field"
					type="password"
					autocomplete="off"
					{...refusedAttrs(`${uid}-${cred.id}-key`, refused.fields.api_key)}
					value={keyDrafts[cred.id] ?? ""}
					placeholder="Paste API key"
					disabled={managed(cred.id)}
					oninput={(e) => (keyDrafts[cred.id] = e.currentTarget.value)}
				/>
			</label>
			<FieldError id="{uid}-{cred.id}-key" words={refused.fields.api_key} />
		{/if}
		<FieldError id="{uid}-{cred.id}-refused" words={refused.message || undefined} />
		<p class="status" data-part="settings-status">{cred.stored
			? "Stored in the OS keychain."
			: settings.keyStoreLocked
				? "The key store is locked, so TST Desk cannot see whether a key is there. Unlock it, then press Test."
				: "No key stored."}</p>
		<p class="uses" data-part="settings-uses">{usesFor(cred.id)}</p>
		{#if managed(cred.id)}<ManagedNote text={managedNote(settings.managed)} />{/if}
		<div class="actions" data-part="settings-actions actions">
			{#if !cred.stored}
				<button
					class="btn"
					data-part="settings-button button"
					type="button"
					disabled={managed(cred.id) || (keyDrafts[cred.id] ?? "").trim() === ""}
					onclick={() => saveRowKey(cred.id, drafts[cred.id] ?? cred.name)}>Save key</button
				>
			{/if}
			<button
				class="btn"
				data-part="settings-button button"
				type="button"
				disabled={!(cred.stored || settings.keyStoreLocked) || testing(cred.id)}
				onclick={() => testKey(cred.id)}>{testing(cred.id) ? "Testing…" : "Test"}</button
			>
			<ConfirmButton
				label="Remove"
				question={`Remove the key ${drafts[cred.id] ?? cred.name}? ${usesFor(cred.id)} The stored key cannot be restored.`}
				ariaLabel={`Remove the key ${cred.name}`}
				disabled={managed(cred.id)}
				onconfirm={() => deleteNamedKey(cred.id)}
			/>
			<!-- Beside the buttons, not under them: the sticky Add form below
			     covers whatever sits under the last row's buttons. -->
			<KeyTestResult test={keyTests[cred.id]} />
		</div>
	</div>
	</SheetGroup>
{/each}

<SheetGroup title="Add a source">
<div class="add" data-part="settings-add group-rows">
<p class="hint" data-part="settings-hint hint">Add a provider source and optional <code>/v1</code> host URL.</p>
<label class="field" data-part="settings-field form-field">
	<span class="field-name" data-part="settings-field-name field-label">Name</span>
	<input
		class="input"
		data-part="settings-input field"
		type="text"
		{...refusedAttrs(`${uid}-name`, adding.fields.name)}
		bind:value={newName}
		placeholder="OpenRouter, vLLM, …"
	/>
</label>
<FieldError id="{uid}-name" words={adding.fields.name} />
<label class="field" data-part="settings-field form-field">
	<span class="field-name" data-part="settings-field-name field-label">Key</span>
	<input
		class="input"
		data-part="settings-input field"
		type="password"
		autocomplete="off"
		{...refusedAttrs(`${uid}-key`, adding.fields.api_key)}
		bind:value={newKey}
		placeholder="Paste API key"
	/>
</label>
<FieldError id="{uid}-key" words={adding.fields.api_key} />
<label class="field" data-part="settings-field form-field">
	<span class="field-name" data-part="settings-field-name field-label">Host</span>
	<input
		class="input"
		data-part="settings-input field"
		type="text"
		{...refusedAttrs(`${uid}-host`, adding.fields.base_url)}
		bind:value={newHost}
		placeholder="http://127.0.0.1:8000/v1"
	/>
</label>
<FieldError id="{uid}-host" words={adding.fields.base_url} />
<FieldError id="{uid}-refused" words={adding.message || undefined} />
{#if addManaged}<ManagedNote text={managedNote(settings.managed)} />{/if}
<div class="actions" data-part="settings-actions actions">
	<button
		class="btn"
		data-part="settings-button button"
		type="button"
		disabled={addManaged || newName.trim() === ""}
		onclick={addSource}>Add source</button
	>
</div>
</div>
</SheetGroup>

<style>
	.hint {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: var(--space-3) 0 0;
	}

	.row {
		margin-top: var(--space-4);
		padding-top: var(--space-3);
		border-top: 1px solid var(--color-hairline);
	}

	.row:first-of-type {
		border-top: 0;
		padding-top: 0;
	}

	.add {
		margin-top: var(--space-4);
		padding-top: var(--space-3);
		padding-bottom: var(--space-1);
		border-top: 1px solid var(--color-hairline);
	}

	.status {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: var(--space-2) 0 0;
	}

	.uses {
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		margin: var(--space-1) 0 0;
	}

	.field {
		display: grid;
		grid-template-columns: 6rem 1fr;
		align-items: center;
		gap: var(--space-3);
		margin-top: var(--space-3);
	}

	.field-name {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.input {
		font-family: var(--font-mono);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-ground);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-2);
	}

	.actions {
		display: flex;
		flex-wrap: wrap;
		align-items: baseline;
		gap: var(--space-2);
		margin-top: var(--space-3);
	}

	.btn {
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.btn:hover:not(:disabled) {
		border-color: var(--color-control-hover);
	}

	.btn:disabled {
		opacity: 0.5;
		cursor: default;
	}
</style>
