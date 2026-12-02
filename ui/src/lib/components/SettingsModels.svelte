<script lang="ts">
	import {
		settings,
		isDiscovered,
		saveSlug,
		splitSharedRole,
		saveTierCredential,
		setBrainEveryMessage,
		selectedCredential,
		credentialHost,
		closeSettings,
		refreshModelCards,
		saveContextWindow,
		chooseEditPreset,
		editTarget,
		roleView,
	} from "../settings.svelte.js";
	import { cardLine, cardNote, imagesLine } from "../model-card";
	import { modelLabel } from "../effort";
	import { MODELS_DOC_URL, openDoc } from "../docs-links";
	import { openAddModel } from "../onboarding.svelte.js";
	import { onMount } from "svelte";
	import { sendToDaemon } from "../connection-status.svelte.js";
	import ModelCatalog from "./ModelCatalog.svelte";
	import ManagedNote from "./ManagedNote.svelte";
	import { isManaged, managedNote } from "../managed";
	// The Brain switch is described by its hint (TD-5412, A11Y-06).
	const uid = $props.id();

	// TD-5197: the daemon refreshes model cards in the background, so the
	// numbers may have changed since the window last asked. Read them fresh
	// each time this page opens.
	onMount(() => sendToDaemon({ type: "get_setup_state" }));

	// TD-5172: the model section leads with the active model and the "Add a
	// model" walkthrough. The per-role editor below it is framed as "Build a
	// team": most people run one model in all three roles and never open it.
	const TIERS = ["brain", "worker", "validator"] as const;

	// TD-5239: a model that is the Grok engine may have no roles. The daemon
	// then sends none, and there is nothing for "Build a team" to edit.
	// TD-5241: the page edits the model chosen here, not only the one new
	// chats use. Its roles come from the daemon either way.
	const target = $derived(editTarget());
	const roles = $derived(roleView());
	const noRoles = $derived(
		settings.hasModel &&
			target !== null &&
			settings.presetEngines[target] === "grok" &&
			Object.keys(roles.slugs).length === 0,
	);

	// What was typed for one model's role is not a draft for another's.
	function pickEdit(name: string): void {
		drafts = {};
		windowDrafts = {};
		chooseEditPreset(name);
	}

	// Both are modal: close Settings so the walkthrough is on top.
	function addModel(): void {
		closeSettings();
		openAddModel();
	}

	const ROLE: Record<(typeof TIERS)[number], { name: string; job: string }> = {
		// JOURNEY1-10: what each role really does, where the choice is made.
		brain: {
			name: "Brain",
			job: "Answers the first two model calls of each chat, and any plan-mode turn. On TST Desk's own engine, every reply names the model that wrote it.",
		},
		worker: {
			name: "Worker",
			job: "Answers everything after that: tool calls, edits, the rest of each answer, plain questions too.",
		},
		validator: { name: "Validator", job: "Checks the work once after a turn that wrote a file." },
	};

	let drafts = $state<Record<string, string>>({});

	function slugValue(tier: string): string {
		return drafts[tier] ?? roles.slugs[tier] ?? "";
	}

	function commitSlug(tier: string): void {
		const next = slugValue(tier).trim();
		if (next === "" || next === roles.slugs[tier]) return;
		saveSlug(tier, next);
	}

	// TD-5189: the context window, editable. Saved on blur or Enter.
	let windowDrafts = $state<Record<string, string>>({});

	function windowValue(tier: string): string {
		return windowDrafts[tier] ?? String(roles.cards[tier]?.context_window ?? "");
	}

	function commitWindow(tier: string): void {
		const raw = windowDrafts[tier];
		delete windowDrafts[tier];
		if (raw === undefined) return;
		const next = Number(raw.replace(/[\s,_]/g, ""));
		saveContextWindow(tier, next);
	}

	// TD-5419: what the organisation's policy pins in the model being edited.
	// A pin anywhere in it holds Refresh, which rewrites every role's card.
	const presetManaged = $derived(target !== null && isManaged(settings.managed, `presets.${target}`));
	// Adding a model makes it the active one, which a pinned default forbids.
	const addManaged = $derived(isManaged(settings.managed, "active_preset"));
	function managed(key: string): boolean {
		return target !== null && isManaged(settings.managed, `presets.${target}.${key}`);
	}

	function credentialLabel(id: string): string {
		return settings.credentials.find((c) => c.id === id)?.name ?? id;
	}
</script>

{#if !settings.hasModel || !settings.activePreset}
	<p class="hint">No model is set up yet. Add one to start chatting.</p>
{:else}
	<p class="hint">
		Active model <strong>{modelLabel(settings.activePreset, settings.presetLabels)}</strong>. New
		chats use it; the model picker under the message box switches any chat.
	</p>
{/if}
<div class="actions">
	<button class="btn" type="button" onclick={addModel} disabled={addManaged}>Add a model</button>
	<button class="btn btn--ghost" type="button" onclick={() => openDoc(MODELS_DOC_URL)}>
		How models work
	</button>
	{#if addManaged}<ManagedNote text={managedNote(settings.managed)} />{/if}
</div>

<ModelCatalog />

{#if settings.hasModel && target !== null && settings.presets.length > 1}
	<label class="field">
		<span class="field-name">Editing</span>
		<select
			class="input"
			aria-label="Model to edit"
			value={target}
			onchange={(e) => pickEdit(e.currentTarget.value)}
		>
			{#each settings.presets as name (name)}
				<option value={name}>{modelLabel(name, settings.presetLabels)}</option>
			{/each}
		</select>
	</label>
	<p class="hint role">
		Choosing a model here does not switch any chat or the model new chats use.
	</p>
{/if}
{#if noRoles}
	<p class="hint">
		{modelLabel(target ?? "", settings.presetLabels)} runs on the Grok CLI, which brings its own
		model, so there are no roles to set here.
	</p>
{:else if settings.hasModel && target !== null}
	<h3 class="heading">Build a team</h3>
	<p class="hint">
		Every turn has three roles. One model can fill all of them, and that is the normal setup. A
		team gives each role its own model: worth it when a strong, costly model should plan while a
		cheaper or local one does the bulk of the work. Edits here change the entry of the model
		chosen above in your config.yaml and apply to new sessions.
	</p>
	{#if presetManaged}<ManagedNote text={managedNote(settings.managed)} />{/if}
	{#each TIERS as tier (tier)}
		<label class="field">
			<span class="field-name">{ROLE[tier].name}</span>
			<input
				class="input"
				type="text"
				aria-label={`${ROLE[tier].name} model`}
				value={slugValue(tier)}
				placeholder={isDiscovered(tier) ? "discovered from the endpoint" : ""}
				disabled={settings.savingTier === tier || managed(tier)}
				oninput={(e) => (drafts[tier] = e.currentTarget.value)}
				onblur={() => commitSlug(tier)}
			/>
		</label>
		<p class="hint role">{ROLE[tier].job}</p>
		{#if tier === "brain"}
			<label class="field">
				<span class="field-name">Brain opens every message</span>
				<input
					type="checkbox"
					role="switch"
					aria-label="Brain opens every message"
					aria-describedby="{uid}-brain-every-help"
					aria-checked={roles.brainEveryMessage}
					checked={roles.brainEveryMessage}
					disabled={settings.savingBrainEveryMessage || managed("brain_every_message")}
					onchange={(e) => setBrainEveryMessage(e.currentTarget.checked)}
				/>
			</label>
			<p class="hint role" id="{uid}-brain-every-help">
				The Brain answers the first two model calls of every message you send, not only of the
				chat. Adds at least one Brain call per message.
			</p>
		{/if}
		<label class="field">
			<span class="field-name">Key</span>
			<select
				class="input"
				value={selectedCredential(tier)}
				disabled={settings.savingCredentialTier === tier || managed(tier)}
				onchange={(e) => saveTierCredential(tier, e.currentTarget.value)}
			>
				{#if roles.loopback[tier]}
					<option value="">None (no key)</option>
				{/if}
				{#each settings.credentials as cred (cred.id)}
					<option value={cred.id}>{cred.name}</option>
				{/each}
				{#if !settings.credentials.some((c) => c.id === selectedCredential(tier)) && selectedCredential(tier) !== ""}
					<option value={selectedCredential(tier)}
						>{credentialLabel(selectedCredential(tier))}</option
					>
				{/if}
			</select>
		</label>
		{#if credentialHost(selectedCredential(tier))}
			<p class="hint host">{credentialHost(selectedCredential(tier))}</p>
		{/if}
		{#if roles.cards[tier]}
			<label class="field">
				<span class="field-name">Context</span>
				<input
					class="input"
					type="text"
					inputmode="numeric"
					aria-label={`${ROLE[tier].name} context window`}
					value={windowValue(tier)}
					disabled={settings.savingWindowTier === tier || managed(tier)}
					oninput={(e) => (windowDrafts[tier] = e.currentTarget.value)}
					onblur={() => commitWindow(tier)}
					onkeydown={(e) => {
						if (e.key === "Enter") e.currentTarget.blur();
					}}
				/>
			</label>
			<p class="hint role">
				Tokens this role can hold before older turns are summarised. Refresh reads it from the
				server when the server says what it serves.
			</p>
			{#if (roles.cards[tier].shared_with ?? []).length > 0}
				<p class="hint role shared">
					Shared entry: in config.yaml this role uses the same entry as
					{(roles.cards[tier].shared_with ?? []).join(", ")}. A change here gives it its own entry
					first, so the others keep theirs.
					<button
						class="btn btn--link"
						type="button"
						disabled={managed(tier)}
						onclick={() => splitSharedRole(tier)}
						>Give this role its own entry</button
					>
				</p>
			{/if}
			<p class="hint role card">{cardLine(roles.cards[tier])}</p>
			{#if cardNote(roles.cards[tier])}
				<p class="hint role">{cardNote(roles.cards[tier])}</p>
			{/if}
			{#if imagesLine(roles.cards[tier])}
				<p class="hint role">{imagesLine(roles.cards[tier])}</p>
			{/if}
		{/if}
	{/each}
	<div class="actions">
		<button
			class="btn"
			type="button"
			disabled={settings.refreshingCards || presetManaged}
			onclick={refreshModelCards}
		>
			{settings.refreshingCards ? "Refreshing…" : "Refresh from servers"}
		</button>
	</div>
	<p class="hint">
		Asks each role's server for its model card and saves the prices, context size and output
		limit it lists. A server on this computer only sets the context size when it says what it
		serves. New chats use them; open chats keep theirs. It also reads whether each model takes
		images, which a role with no vision setting follows; that is not saved to config.yaml.
	</p>
	{#if TIERS.some((t) => isDiscovered(t))}
		<p class="hint">
			A role left blank asks the endpoint for its model each run. Naming one here pins it.
		</p>
	{/if}
	<p class="hint">
		To list a team on its own in the picker, give its entry <code>picker: team</code> in config.yaml.
		The guide has an example.
	</p>
{/if}

<style>
	.hint {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: var(--space-3) 0 0;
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

	.host {
		margin-top: var(--space-1);
		font-family: var(--font-mono);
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

	.input:disabled {
		opacity: 0.6;
	}

	.card {
		font-family: var(--font-mono);
	}

	.btn:disabled {
		opacity: 0.6;
		cursor: default;
	}

	.heading {
		margin: var(--space-5) 0 0;
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
	}

	.role {
		margin: var(--space-1) 0 0 calc(6rem + var(--space-3));
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	.actions {
		display: flex;
		gap: var(--space-2);
		margin-top: var(--space-3);
	}

	.btn {
		font-size: var(--text-sm);
		padding: var(--space-1) var(--space-3);
		border-radius: var(--radius-sm);
		border: var(--border-width) solid var(--color-hairline);
		background: var(--color-ground);
		color: var(--color-ink);
		cursor: pointer;
	}

	.btn--ghost {
		border-color: transparent;
		background: transparent;
		color: var(--color-ink-secondary);
	}
</style>
