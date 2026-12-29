<script lang="ts">
	import {
		settings,
		isDiscovered,
		saveSlug,
		splitSharedRole,
		saveTierCredential,
		setBrainEveryMessage,
		setPromptCache,
		selectedCredential,
		credentialHost,
		closeSettings,
		refreshModelCards,
		saveContextWindow,
		chooseEditPreset,
		editTarget,
		roleView,
	} from "../settings.svelte.js";
	import { cardLine, cardNote, imagesLine, windowLine } from "../model-card";
	import { modelLabel } from "../effort";
	import { MODELS_DOC_URL, openDoc } from "../docs-links";
	import { openAddModel } from "../onboarding.svelte.js";
	import { onDestroy, onMount } from "svelte";
	import { refusedAttrs } from "../field-error";
	import {
		awaitAnswer,
		clearRefusal,
		forgetForms,
		NOT_A_WHOLE_NUMBER,
		refusalOf,
		showRefusal,
	} from "../form-refusals.svelte.js";
	import { sendToDaemon } from "../connection-status.svelte.js";
	import FieldError from "./FieldError.svelte";
	import ModelCatalog from "./ModelCatalog.svelte";
	import ManagedNote from "./ManagedNote.svelte";
	import { isManaged, managedNote } from "../managed";
	import SheetGroup from "./SheetGroup.svelte";
	import { look } from "../looks/store.svelte.js";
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
		forgetForms("model");
		chooseEditPreset(name);
	}
	onDestroy(() => forgetForms("model"));

	// Both are modal: close Settings so the walkthrough is on top.
	function addModel(): void {
		closeSettings();
		openAddModel();
	}

	const ROLE: Record<(typeof TIERS)[number], { name: string; job: string }> = {
		brain: { name: "Brain", job: "Planning and opening turns." },
		worker: { name: "Worker", job: "Tool calls, edits, and follow-up turns." },
		validator: { name: "Validator", job: "Optional check after file writes." },
	};

	const hasDistinctRoles = $derived(
		new Set(TIERS.map((t) => roles.slugs[t] ?? "").filter((s) => s !== "")).size > 1,
	);

	let drafts = $state<Record<string, string>>({});

	function slugValue(tier: string): string {
		return drafts[tier] ?? roles.slugs[tier] ?? "";
	}

	function commitSlug(tier: string): void {
		const next = slugValue(tier).trim();
		const form = `model:${tier}:slug`;
		if (next === "" || next === roles.slugs[tier]) {
			clearRefusal(form);
			return;
		}
		awaitAnswer(saveSlug(tier, next), {
			form,
			kind: "set_tier_slug",
			fields: ["slug"],
			landed: () => roles.slugs[tier] === next,
			saved: () => delete drafts[tier],
		});
	}

	// TD-5189: the context window, editable. Saved on blur or Enter. A size
	// the computer refuses stays typed, with the reason under it (TD-5537).
	let windowDrafts = $state<Record<string, string>>({});

	function windowValue(tier: string): string {
		return windowDrafts[tier] ?? String(roles.cards[tier]?.context_window ?? "");
	}

	function commitWindow(tier: string): void {
		const raw = windowDrafts[tier]?.replace(/[\s,_]/g, "");
		const form = `model:${tier}:window`;
		const next = Number(raw);
		// Left empty or as it was: the stored size shows again.
		if (raw === undefined || raw === "" || next === roles.cards[tier]?.context_window) {
			delete windowDrafts[tier];
			clearRefusal(form);
			return;
		}
		if (!Number.isInteger(next)) {
			showRefusal(form, { fields: { context_window: NOT_A_WHOLE_NUMBER } });
			return;
		}
		awaitAnswer(saveContextWindow(tier, next), {
			form,
			kind: "set_tier_context_window",
			fields: ["context_window"],
			landed: () => roles.cards[tier]?.context_window === next,
			saved: () => delete windowDrafts[tier],
		});
	}

	// TD-5595: what a small window is good for. The default model's stands under its name, so
	// here it is said for another model, and for a role with another window than the Brain's.
	function windowHint(tier: string): string | null {
		const own = roles.cards[tier]?.context_window;
		const said = tier === "brain" ? target === settings.activePreset : own === roles.cards.brain?.context_window;
		return said ? null : windowLine(own);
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
	<p class="hint" data-part="settings-hint hint">Add a model to start chatting.</p>
{:else}
	<p class="hint" data-part="settings-hint hint">
		Default: <strong>{modelLabel(settings.activePreset, settings.presetLabels)}</strong>
	</p>
	{#if windowLine(settings.tierCards.brain?.context_window)}
		<p class="hint" data-part="settings-hint hint">{windowLine(settings.tierCards.brain?.context_window)}</p>
	{/if}
{/if}
<div class="actions" data-part="settings-actions actions">
	<button class="btn" data-part="settings-button button" type="button" onclick={addModel} disabled={addManaged}>Add a model</button>
	<button class="btn btn--ghost" data-part="settings-button button button-quiet" type="button" onclick={() => openDoc(MODELS_DOC_URL)}>
		How models work
	</button>
	{#if addManaged}<ManagedNote text={managedNote(settings.managed)} />{/if}
</div>

<ModelCatalog />

{#if noRoles}
	<p class="hint" data-part="settings-hint hint">
		{modelLabel(target ?? "", settings.presetLabels)} uses the Grok CLI's own model.
	</p>
{:else if settings.hasModel && target !== null}
	<details class="roles-fold" data-part="settings-roles-fold fold" open={hasDistinctRoles}>
		<summary class="roles-summary" data-part="settings-roles-summary fold-summary">Team roles &amp; model details</summary>
		{#if settings.presets.length > 1}
			<label class="field" data-part="settings-field form-field">
				<span class="field-name" data-part="settings-field-name field-label">Editing</span>
				<select
					class="input"
					data-part="settings-input field"
					aria-label="Model to edit"
					value={target}
					onchange={(e) => pickEdit(e.currentTarget.value)}
				>
					{#each settings.presets as name (name)}
						<option value={name}>{modelLabel(name, settings.presetLabels)}</option>
					{/each}
				</select>
			</label>
		{/if}
		{#if presetManaged}<ManagedNote text={managedNote(settings.managed)} />{/if}
		{#each TIERS as tier (tier)}
			{@const slugRefused = refusalOf(`model:${tier}:slug`)}
			{@const windowRefused = refusalOf(`model:${tier}:window`)}
			<SheetGroup title={ROLE[tier].name}>
			<label class="field" data-part="settings-field settings-role-model form-field">
				<span class="field-name" data-part="settings-field-name field-label">{look.current === "retro" ? "Model" : ROLE[tier].name}</span>
				<input
					class="input"
					data-part="settings-input field"
					type="text"
					aria-label={`${ROLE[tier].name} model`}
					{...refusedAttrs(`${uid}-${tier}-slug`, slugRefused.fields.slug)}
					value={slugValue(tier)}
					placeholder={isDiscovered(tier) ? "auto-discovered" : ""}
					disabled={settings.savingTier === tier || managed(tier)}
					oninput={(e) => (drafts[tier] = e.currentTarget.value)}
					onblur={() => commitSlug(tier)}
				/>
			</label>
			<FieldError
				id="{uid}-{tier}-slug"
				words={slugRefused.fields.slug ?? (slugRefused.message || undefined)}
			/>
			<p class="hint role" data-part="settings-hint hint">{ROLE[tier].job}</p>
			{#if tier === "brain"}
				<label class="field" data-part="settings-field form-field">
					<span class="field-name" data-part="settings-field-name field-label">Brain opens every message</span>
					<input
						data-part="checkbox"
						type="checkbox"
						role="switch"
						aria-label="Brain opens every message"
						aria-checked={roles.brainEveryMessage}
						checked={roles.brainEveryMessage}
						disabled={settings.savingBrainEveryMessage || managed("brain_every_message")}
						onchange={(e) => {
							setBrainEveryMessage(e.currentTarget.checked);
							// The box shows what is stored: it moves with the answer, and
							// stays when the change was not sent or was refused.
							e.currentTarget.checked = roles.brainEveryMessage;
						}}
					/>
				</label>
			{/if}
			<label class="field" data-part="settings-field form-field">
				<span class="field-name" data-part="settings-field-name field-label">Key</span>
				<select
					class="input"
					data-part="settings-input field"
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
				<p class="hint host" data-part="settings-hint hint">{credentialHost(selectedCredential(tier))}</p>
			{/if}
			{#if roles.cards[tier]}
				<label class="field" data-part="settings-field form-field">
					<span class="field-name" data-part="settings-field-name field-label">Context</span>
					<input
						class="input"
						data-part="settings-input field"
						type="text"
						inputmode="numeric"
						aria-label={`${ROLE[tier].name} context window`}
						{...refusedAttrs(`${uid}-${tier}-window`, windowRefused.fields.context_window)}
						value={windowValue(tier)}
						disabled={settings.savingWindowTier === tier || managed(tier)}
						oninput={(e) => (windowDrafts[tier] = e.currentTarget.value)}
						onblur={() => commitWindow(tier)}
						onkeydown={(e) => {
							if (e.key === "Enter") e.currentTarget.blur();
						}}
					/>
				</label>
				<FieldError
					id="{uid}-{tier}-window"
					words={windowRefused.fields.context_window ?? (windowRefused.message || undefined)}
				/>
				{#if windowHint(tier)}
					<p class="hint role" data-part="settings-hint hint">{windowHint(tier)}</p>
				{/if}
				{#if typeof roles.cards[tier].prompt_cache === "boolean"}
					<label class="field" data-part="settings-field form-field">
						<span class="field-name" data-part="settings-field-name field-label">Prompt caching</span>
						<input
							data-part="checkbox"
							type="checkbox"
							role="switch"
							aria-label={`${ROLE[tier].name} prompt caching`}
							aria-describedby={`${uid}-${tier}-cache`}
							aria-checked={roles.cards[tier].prompt_cache}
							checked={roles.cards[tier].prompt_cache}
							disabled={settings.savingPromptCacheTier === tier || managed(tier)}
							onchange={(e) => {
								setPromptCache(tier, e.currentTarget.checked);
								e.currentTarget.checked = roles.cards[tier].prompt_cache ?? false; // as above
							}}
						/>
					</label>
					<p class="hint role" data-part="settings-hint hint" id={`${uid}-${tier}-cache`}>
						The provider keeps the chat so far and charges less to read it again. A change applies
						to new chats.
					</p>
				{/if}
				{#if (roles.cards[tier].shared_with ?? []).length > 0}
					<p class="hint role shared" data-part="settings-hint hint">
						Shared with {(roles.cards[tier].shared_with ?? []).join(", ")}.
						<button
							class="btn btn--link"
							data-part="settings-button link-button"
							type="button"
							disabled={managed(tier)}
							onclick={() => splitSharedRole(tier)}>Split entry</button
						>
					</p>
				{/if}
				<p class="hint role card" data-part="settings-hint hint">{cardLine(roles.cards[tier])}</p>
				{#if cardNote(roles.cards[tier])}
					<p class="hint role" data-part="settings-hint hint">{cardNote(roles.cards[tier])}</p>
				{/if}
				{#if imagesLine(roles.cards[tier])}
					<p class="hint role" data-part="settings-hint hint">{imagesLine(roles.cards[tier])}</p>
				{/if}
			{/if}
			</SheetGroup>
		{/each}
		<div class="actions" data-part="settings-actions actions">
			<button
				class="btn"
				data-part="settings-button button"
				type="button"
				disabled={settings.refreshingCards || presetManaged}
				onclick={refreshModelCards}
			>
				{settings.refreshingCards ? "Refreshing…" : "Refresh from servers"}
			</button>
		</div>
	</details>
{/if}

<style>
	.roles-fold {
		margin-top: var(--space-4);
		border-top: var(--border-width) solid var(--color-hairline);
		padding-top: var(--space-3);
	}

	.roles-summary {
		font-size: var(--text-sm);
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
		cursor: pointer;
	}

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
