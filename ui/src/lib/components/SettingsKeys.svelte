<script lang="ts">
	import ConfirmButton from './ConfirmButton.svelte';
	// Named API keys (TD-1717). Presence and given names only — the secret
	// never enters the settings store. Test shows its verdict on the row it
	// was pressed on (TD-5200).
	import {
		settings,
		storeNamedKey,
		createNamedSource,
		renameCredential,
		saveCredentialHost,
		deleteNamedKey,
	} from "../settings.svelte.js";
	import { keyTests, testKey } from "../key-tests.svelte.js";
	import KeyTestResult from "./KeyTestResult.svelte";
	import ManagedNote from "./ManagedNote.svelte";
	import { isManaged, managedNote } from "../managed";

	let newName = $state("");
	let newKey = $state("");
	let newHost = $state("");
	let drafts = $state<Record<string, string>>({});
	let hostDrafts = $state<Record<string, string>>({});
	let keyDrafts = $state<Record<string, string>>({});

	function addSource(): void {
		if (newName.trim() === "") return;
		if (newKey.trim() !== "") {
			storeNamedKey(newName, newKey, undefined, newHost);
		} else {
			createNamedSource(newName, newHost);
		}
		newName = "";
		newKey = "";
		newHost = "";
	}

	function saveRowKey(id: string, name: string): void {
		const key = (keyDrafts[id] ?? "").trim();
		if (key === "") return;
		storeNamedKey(name, key, id);
		keyDrafts[id] = "";
	}

	function commitName(id: string): void {
		const next = (drafts[id] ?? "").trim();
		const current = settings.credentials.find((c) => c.id === id)?.name;
		if (next === "" || next === current) return;
		renameCredential(id, next);
	}

	function hostValue(id: string, stored: string | null | undefined): string {
		return hostDrafts[id] ?? stored ?? "";
	}

	function commitHost(id: string, name: string): void {
		const current = (settings.credentials.find((c) => c.id === id)?.base_url ?? "").trim();
		const next = (hostDrafts[id] ?? current).trim();
		if (next === current) return;
		saveCredentialHost(id, name, next);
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
	<p class="hint">
		The active preset runs on a local endpoint, so no key is sent unless a tier is bound to one
		below.
	</p>
{/if}

{#each settings.credentials as cred (cred.id)}
	<div class="row">
		<label class="field">
			<span class="field-name">Name</span>
			<input
				class="input"
				type="text"
				value={drafts[cred.id] ?? cred.name}
				disabled={managed(cred.id)}
				oninput={(e) => (drafts[cred.id] = e.currentTarget.value)}
				onblur={() => commitName(cred.id)}
			/>
		</label>
		<label class="field">
			<span class="field-name">Host</span>
			<input
				class="input"
				type="text"
				value={hostValue(cred.id, cred.base_url)}
				placeholder="preset URL"
				disabled={managed(cred.id)}
				oninput={(e) => (hostDrafts[cred.id] = e.currentTarget.value)}
				onblur={() => commitHost(cred.id, drafts[cred.id] ?? cred.name)}
			/>
		</label>
		{#if !cred.stored}
			<label class="field">
				<span class="field-name">Key</span>
				<input
					class="input"
					type="password"
					autocomplete="off"
					value={keyDrafts[cred.id] ?? ""}
					placeholder="Paste API key"
					disabled={managed(cred.id)}
					oninput={(e) => (keyDrafts[cred.id] = e.currentTarget.value)}
				/>
			</label>
		{/if}
		<p class="status">{cred.stored ? "Stored in the OS keychain." : "No key stored."}</p>
		<p class="uses">{usesFor(cred.id)}</p>
		{#if managed(cred.id)}<ManagedNote text={managedNote(settings.managed)} />{/if}
		<div class="actions">
			{#if !cred.stored}
				<button
					class="btn"
					type="button"
					disabled={managed(cred.id) || (keyDrafts[cred.id] ?? "").trim() === ""}
					onclick={() => saveRowKey(cred.id, drafts[cred.id] ?? cred.name)}>Save key</button
				>
			{/if}
			<button
				class="btn"
				type="button"
				disabled={!cred.stored || testing(cred.id)}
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
{/each}

<div class="add">
<p class="hint">
	Add a source — the name is what Model settings will show. Host is the OpenAI-compatible
	<code>/v1</code> URL this key talks to; leave it blank to keep the preset's endpoint. Key can
	wait.
</p>
<label class="field">
	<span class="field-name">Name</span>
	<input class="input" type="text" bind:value={newName} placeholder="OpenRouter, vLLM, …" />
</label>
<label class="field">
	<span class="field-name">Key</span>
	<input
		class="input"
		type="password"
		autocomplete="off"
		bind:value={newKey}
		placeholder="Paste API key"
	/>
</label>
<label class="field">
	<span class="field-name">Host</span>
	<input
		class="input"
		type="text"
		bind:value={newHost}
		placeholder="http://127.0.0.1:8000/v1"
	/>
</label>
{#if addManaged}<ManagedNote text={managedNote(settings.managed)} />{/if}
<div class="actions">
	<button
		class="btn"
		type="button"
		disabled={addManaged || newName.trim() === ""}
		onclick={addSource}>Add source</button
	>
</div>
</div>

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
		position: sticky;
		bottom: 0;
		z-index: 1;
		margin-top: var(--space-4);
		padding-top: var(--space-3);
		padding-bottom: var(--space-1);
		background: var(--color-lifted);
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
		border-color: var(--color-accent);
	}

	.btn:disabled {
		opacity: 0.5;
		cursor: default;
	}
</style>
