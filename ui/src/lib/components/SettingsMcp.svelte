<script lang="ts">
	import ConfirmButton from './ConfirmButton.svelte';
	// MCP servers (TD-4403). The list is daemon truth from setup_state.
	// Command is argv tokens. A token goes to the keychain (TD-5110): the
	// value field is write-only and is cleared once the keychain has it. A
	// refused server or token stays typed, with the reason beside it (TD-5537).
	import {
		settings,
		saveMcpServer,
		setMcpServerEnabled,
		deleteMcpServer,
		saveMcpSecret,
		deleteMcpSecret,
		type McpServerRow,
		type McpValueRow,
	} from "../settings.svelte.js";
	import { originWords, permissionCopy } from "../phone-permissions";
	import { onDestroy } from "svelte";
	import { refusedAttrs } from "../field-error";
	import { awaitAnswer, forgetForms, refusalOf } from "../form-refusals.svelte.js";
	import FieldError from "./FieldError.svelte";
	import SettingsMcpImport from "./SettingsMcpImport.svelte";
	import ManagedNote from "./ManagedNote.svelte";
	import ManagedScope from "./ManagedScope.svelte";
	import { isManaged, managedNote, mcpRefusal } from "../managed";
	import SheetGroup from "./SheetGroup.svelte";

	// A server is a command the computer runs, so off the computer the page
	// is the list and nothing else, and the daemon refuses the rest, unless
	// the computer switched "MCP servers" on for phones (TD-5279). The
	// caller decides; told nothing, this is the computer's own page.
	// A server's switch is named by its id (TD-5412, A11Y-06).
	const uid = $props.id();
	let { canManage = true }: { canManage?: boolean } = $props();
	const offNote = permissionCopy("mcp_servers")?.offOnPhone ?? "";

	let draftId = $state("");
	let draftTransport = $state<"stdio" | "http">("stdio");
	let draftCommand = $state<string[]>([""]);
	let draftUrl = $state("");
	let secretNames = $state<Record<string, string>>({});
	let secretValues = $state<Record<string, string>>({});

	const adding = $derived(refusalOf("mcp"));
	onDestroy(() => forgetForms("mcp"));

	// TD-5419: a server the policy pins is read-only here; one its allow-list
	// refuses is listed with the daemon's reason, since it never starts.
	function held(id: string): boolean {
		return isManaged(settings.managed, `mcp.servers.${id}`);
	}

	function canSaveSecret(id: string): boolean {
		return (secretNames[id] ?? "").trim() !== "" && (secretValues[id] ?? "").trim() !== "";
	}

	function saveSecret(id: string): void {
		if (!canSaveSecret(id)) return;
		const name = (secretNames[id] ?? "").trim().toLowerCase();
		awaitAnswer(saveMcpSecret(id, secretNames[id] ?? "", secretValues[id] ?? ""), {
			form: `mcp:${id}`,
			kind: "set_mcp_secret",
			fields: ["name", "value"],
			landed: () =>
				(settings.mcpServers.find((s) => s.id === id)?.values ?? []).some(
					(v) => v.name.toLowerCase() === name && v.source === "keychain" && v.stored,
				),
			saved: () => {
				secretNames[id] = "";
				secretValues[id] = "";
			},
		});
	}

	function valueLabel(server: McpServerRow): string {
		return server.transport === "stdio" ? "env" : "header";
	}

	function valueState(value: McpValueRow): string {
		if (value.source === "literal") return "set in config.yaml";
		return value.stored ? "in the keychain" : "not stored — save it again";
	}

	function addArg(): void {
		draftCommand = [...draftCommand, ""];
	}

	function setArg(index: number, value: string): void {
		draftCommand = draftCommand.map((token, i) => (i === index ? value : token));
	}

	function removeArg(index: number): void {
		draftCommand = draftCommand.filter((_, i) => i !== index);
		if (draftCommand.length === 0) draftCommand = [""];
	}

	function addServer(): void {
		const id = draftId.trim();
		const command = draftCommand.map((t) => t.trim()).filter((t) => t !== "");
		const url = draftUrl.trim();
		if (id === "") return;
		if (draftTransport === "stdio" && command.length === 0) return;
		if (draftTransport === "http" && url === "") return;
		const row: McpServerRow = {
			id,
			transport: draftTransport,
			command: draftTransport === "stdio" ? command : [],
			url: draftTransport === "http" ? url : "",
			enabled: true,
		};
		awaitAnswer(saveMcpServer(row), {
			form: "mcp",
			kind: "set_mcp_server",
			fields: ["id", draftTransport === "stdio" ? "command" : "url"],
			landed: () => settings.mcpServers.some((s) => sameServer(s, row)),
			saved: () => {
				draftId = "";
				draftTransport = "stdio";
				draftCommand = [""];
				draftUrl = "";
			},
		});
	}

	function sameServer(a: McpServerRow, b: McpServerRow): boolean {
		return (
			a.id === b.id &&
			a.transport === b.transport &&
			a.url === b.url &&
			a.command.join("\n") === b.command.join("\n")
		);
	}

	function canAdd(): boolean {
		if (draftId.trim() === "" || held(draftId.trim())) return false;
		if (draftTransport === "stdio") {
			return draftCommand.some((t) => t.trim() !== "");
		}
		return draftUrl.trim() !== "";
	}
</script>

<p class="hint" data-part="settings-hint hint">
	MCP servers available to new sessions. Secrets are stored in the OS keychain.
</p>

{#if settings.mcpServers.length === 0}
	<p class="hint" data-part="settings-hint hint">No servers listed.</p>
{/if}

{#each settings.mcpServers as server (server.id)}
	{@const refused = refusalOf(`mcp:${server.id}`)}
	<div class="row" data-part="settings-row group-frame">
		<p class="name" data-part="settings-name group-title" id="{uid}-server-{server.id}">{server.id}</p>
		<p class="meta" data-part="settings-meta">
			{server.transport}
			{#if server.transport === "stdio"}
				· {server.command.join(" ") || "(no command)"}
			{:else}
				· {server.url || "(no url)"}
			{/if}
		</p>
		{#if server.originDevice}
			<p class="meta origin" data-part="settings-meta">{originWords(server.originDevice, server.originAt)}</p>
		{/if}
		{#each server.excludedTools ?? [] as tool (tool.name)}
			<p class="excluded" data-part="settings-excluded">Left out {tool.name}: {tool.reason}</p>
		{/each}
		{#if mcpRefusal(settings.managed, server.id)}
			<p class="excluded" data-part="settings-excluded">{mcpRefusal(settings.managed, server.id)}</p>
		{/if}
		{#if held(server.id)}<ManagedNote text={managedNote(settings.managed)} />{/if}
		{#each server.values ?? [] as value (value.name)}
			<div class="value" data-part="settings-value">
				<p class="meta" data-part="settings-meta">
					{valueLabel(server)}
					{value.name} · {valueState(value)}
				</p>
				{#if canManage}
				<ConfirmButton
					label="Remove"
					question={`Remove ${value.name} from ${server.id}?`}
					ariaLabel={`Remove ${value.name} from ${server.id}`}
					disabled={held(server.id)}
					onconfirm={() => deleteMcpSecret(server.id, value.name)}
				/>
				{/if}
			</div>
		{/each}
		{#if canManage}
		<ManagedScope held={held(server.id)}>
		<div class="actions" data-part="settings-actions actions">
			<button
				class="btn"
				data-part="settings-switch switch"
				class:btn--on={server.enabled}
				data-state={server.enabled ? 'on' : 'off'}
				type="button"
				role="switch"
				aria-labelledby="{uid}-server-{server.id}"
				aria-checked={server.enabled}
				onclick={() => setMcpServerEnabled(server.id, !server.enabled)}
				>{server.enabled ? "On" : "Off"}</button
			>
			<ConfirmButton
				label="Remove"
				question={`Remove the MCP server ${server.id}?`}
				ariaLabel={`Remove the MCP server ${server.id}`}
				onconfirm={() => deleteMcpServer(server.id)}
			/>
		</div>
		<details class="secret-fold" data-part="settings-secret-fold fold">
			<summary class="secret-summary" data-part="settings-secret-summary fold-summary">Add key / token</summary>
			<label class="field" data-part="settings-field form-field">
				<span class="field-name" data-part="settings-field-name field-label">{server.transport === "stdio" ? "Env var" : "Header"}</span>
				<input
					class="input"
					data-part="settings-input field"
					type="text"
					{...refusedAttrs(`${uid}-${server.id}-name`, refused.fields.name)}
					autocomplete="off"
					value={secretNames[server.id] ?? ""}
					placeholder={server.transport === "stdio" ? "GITHUB_TOKEN" : "Authorization"}
					oninput={(e) => (secretNames[server.id] = e.currentTarget.value)}
				/>
			</label>
			<FieldError id="{uid}-{server.id}-name" words={refused.fields.name} />
			<label class="field" data-part="settings-field form-field">
				<span class="field-name" data-part="settings-field-name field-label">Value</span>
				<input
					class="input"
					data-part="settings-input field"
					type="password"
					{...refusedAttrs(`${uid}-${server.id}-value`, refused.fields.value)}
					autocomplete="off"
					value={secretValues[server.id] ?? ""}
					placeholder={server.transport === "stdio" ? "Paste token" : "Bearer …"}
					oninput={(e) => (secretValues[server.id] = e.currentTarget.value)}
				/>
			</label>
			<FieldError id="{uid}-{server.id}-value" words={refused.fields.value} />
			<FieldError id="{uid}-{server.id}-refused" words={refused.message || undefined} />
			<div class="actions" data-part="settings-actions actions">
				<button
					class="btn"
					data-part="settings-button button"
					type="button"
					disabled={!canSaveSecret(server.id)}
					onclick={() => saveSecret(server.id)}>Save to keychain</button
				>
			</div>
		</details>
		</ManagedScope>
		{:else}
			<p class="meta state" data-part="settings-meta">{server.enabled ? "On" : "Off"}</p>
		{/if}
	</div>
{/each}

{#if canManage}
<SheetGroup title="Add a server">
<p class="hint" data-part="settings-hint hint">Add a server — id is a lowercase slug.</p>
<label class="field" data-part="settings-field form-field">
	<span class="field-name" data-part="settings-field-name field-label">Id</span>
	<input
		class="input"
		data-part="settings-input field"
		type="text"
		{...refusedAttrs(`${uid}-id`, adding.fields.id)}
		bind:value={draftId}
		placeholder="example"
	/>
</label>
<FieldError id="{uid}-id" words={adding.fields.id} />
<div class="field" data-part="settings-field">
	<span class="field-name" data-part="settings-field-name field-label">Transport</span>
	<div class="group" data-part="settings-group choices" role="radiogroup" aria-label="Transport">
		<button
			class="choice"
			data-part="settings-choice choice"
			class:choice--active={draftTransport === "stdio"}
			data-state={draftTransport === "stdio" ? 'active' : undefined}
			type="button"
			role="radio"
			aria-checked={draftTransport === "stdio"}
			onclick={() => (draftTransport = "stdio")}>stdio</button
		>
		<button
			class="choice"
			data-part="settings-choice choice"
			class:choice--active={draftTransport === "http"}
			data-state={draftTransport === "http" ? 'active' : undefined}
			type="button"
			role="radio"
			aria-checked={draftTransport === "http"}
			onclick={() => (draftTransport = "http")}>http</button
		>
	</div>
</div>
{#if draftTransport === "stdio"}
	{#each draftCommand as token, i (i)}
		<label class="field" data-part="settings-field form-field">
			<span class="field-name" data-part="settings-field-name field-label">{i === 0 ? "Command" : "Arg"}</span>
			<input
				class="input"
				data-part="settings-input field"
				type="text"
				{...i === 0 ? refusedAttrs(`${uid}-command`, adding.fields.command) : {}}
				value={token}
				placeholder={i === 0 ? "npx" : "-y"}
				oninput={(e) => setArg(i, e.currentTarget.value)}
			/>
			<button class="btn" data-part="settings-button button" type="button" onclick={() => removeArg(i)}>Remove</button>
		</label>
	{/each}
	<FieldError id="{uid}-command" words={adding.fields.command} />
	<div class="actions" data-part="settings-actions actions">
		<button class="btn" data-part="settings-button button" type="button" onclick={addArg}>Add argument</button>
	</div>
{:else}
	<label class="field" data-part="settings-field form-field">
		<span class="field-name" data-part="settings-field-name field-label">URL</span>
		<input
			class="input"
			data-part="settings-input field"
			type="text"
			{...refusedAttrs(`${uid}-url`, adding.fields.url)}
			bind:value={draftUrl}
			placeholder="http://127.0.0.1:8765/mcp"
		/>
	</label>
	<FieldError id="{uid}-url" words={adding.fields.url} />
{/if}
{#if draftId.trim() !== "" && held(draftId.trim())}
	<ManagedNote text={managedNote(settings.managed)} />
{/if}
<FieldError id="{uid}-refused" words={adding.message || undefined} />
<div class="actions" data-part="settings-actions actions">
	<button class="btn" data-part="settings-button button" type="button" disabled={!canAdd()} onclick={addServer}>Add server</button>
</div>
</SheetGroup>
<SettingsMcpImport />
{:else}
	<p class="hint" data-part="settings-hint hint">{offNote}</p>
{/if}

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

	.name {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		font-family: var(--font-mono);
		color: var(--color-ink);
		margin: 0;
	}

	.meta {
		font-size: var(--text-sm);
		font-family: var(--font-mono);
		color: var(--color-ink-secondary);
		margin: var(--space-1) 0 0;
		overflow-wrap: anywhere;
	}

	.value {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-2);
	}

	.excluded {
		font-size: var(--text-sm);
		color: var(--color-warn);
		margin: var(--space-1) 0 0;
		overflow-wrap: anywhere;
	}

	.field {
		display: grid;
		grid-template-columns: 6rem 1fr auto;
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

	.group {
		display: inline-flex;
		gap: var(--space-1);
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

	.choice--active {
		color: var(--color-on-selected);
		background: var(--color-selected);
		border-color: var(--color-selected);
	}

	.actions {
		display: flex;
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

	.btn--on {
		color: var(--color-on-selected);
		background: var(--color-selected);
		border-color: var(--color-selected);
	}

	.secret-fold {
		margin-top: var(--space-2);
	}

	.secret-summary {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		cursor: pointer;
	}
</style>
