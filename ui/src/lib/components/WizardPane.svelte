<script lang="ts">
	import { tick } from "svelte";
	import { modal } from "../modal";
	// First-run wizard (TD-1101, TD-5172): welcome → Add a model → workspace →
	// done. "Add a model" walks server URL → key → pick a model → label →
	// test message. Every step is skippable-with-consequence (stated next to
	// the skip link); nothing is forced. All daemon contact rides the
	// onboarding store — this component renders state and forwards clicks.
	import {
		onboarding,
		WIZARD_STEPS,
		nextStep,
		backStep,
		closeWizard,
		setModelUrl,
		useModelKeyStep,
		listModels,
		pickModel,
		pickManualModel,
		addModel,
		testModel,
		backModelStep,
		isLocalUrl,
		chooseWorkspace,
		finish,
	} from '../onboarding.svelte.js';
	import { MODELS_DOC_URL, openDoc } from '../docs-links';
	import { refusedAttrs } from '../field-error';
	import LocalServerScan from './LocalServerScan.svelte';
	import ModelWindow from './ModelWindow.svelte';
	import { states } from "../looks/parts";

	let urlInput = $state('');
	let filter = $state('');
	let manualSlug = $state('');
	let labelInput = $state('');
	let descriptionInput = $state('');

	const stepIndex = $derived(WIZARD_STEPS.indexOf(onboarding.step));

	// Each step's focus target is its title (TD-5405): a screen reader reads
	// the new step, and Tab goes on to its controls.
	let firstStep = true;
	$effect(() => {
		void onboarding.step;
		if (!onboarding.open) {
			firstStep = true;
			return;
		}
		if (firstStep) {
			firstStep = false; // the modal's own first focus covers the opening step
			return;
		}
		void tick().then(() => document.querySelector<HTMLElement>(".wizard-overlay .step-title")?.focus());
	});
	const form = $derived(onboarding.model);

	// A failed check says why aloud and puts the person back on the field to
	// correct (TD-5537); it used to be a line of text nothing announced.
	const uid = $props.id();
	const whyId = `${uid}-why`;
	$effect(() => {
		if (!form.listError && !form.addError) return;
		void tick().then(() =>
			document.querySelector<HTMLElement>('.wizard-overlay [aria-invalid="true"]')?.focus(),
		);
	});
	const shown = $derived(
		form.models.filter((m) => m.id.toLowerCase().includes(filter.trim().toLowerCase()))
	);

	// The label fields start from the store's guess each time a model is picked.
	$effect(() => {
		if (form.sub === 'label') {
			labelInput = form.label;
			descriptionInput = form.description;
		}
	});

	function price(value: number | null | undefined): string {
		return value === null || value === undefined ? '' : `$${value.toFixed(2)}`;
	}

	async function pickFolder(): Promise<void> {
		const { open } = await import('@tauri-apps/plugin-dialog');
		const chosen = await open({ directory: true, multiple: false });
		if (typeof chosen === 'string' && chosen.length > 0) chooseWorkspace(chosen);
	}
</script>

{#if onboarding.open}
	<!-- svelte-ignore a11y_click_events_have_key_events -->
	<div
		class="wizard-overlay"
		data-part="wizard-overlay overlay"
		role="dialog"
		tabindex="-1"
		aria-modal="true"
		aria-label="First-run setup"
		use:modal={{ initial: ".step-title", onclose: closeWizard }}
		onclick={(e) => {
			if (e.target === e.currentTarget) closeWizard();
		}}
	>
		<div class="wizard" data-part="wizard dialog">
			<div class="dots" data-part="wizard-dots" aria-hidden="true">
				{#each WIZARD_STEPS as _s, i}
					<span class="dot" data-part="wizard-dot dot" class:dot--done={i <= stepIndex} data-state={i <= stepIndex ? 'done' : undefined}></span>
				{/each}
			</div>

			{#if onboarding.step === 'welcome'}
				<h1 class="step-title" data-part="wizard-step-title dialog-title title" tabindex="-1">Welcome to TST Desk</h1>
				<p class="step-body" data-part="wizard-step-body">
					Add a model and pick a workspace folder. You can change both later in Settings.
				</p>
				<div class="actions" data-part="wizard-actions actions dialog-actions">
					<button class="btn btn--ghost" data-part="wizard-button button button-quiet" type="button" onclick={() => openDoc(MODELS_DOC_URL)}>
						How models work
					</button>
					<button class="btn btn--primary" data-part="wizard-button button button-primary" type="button" onclick={nextStep}>Get started</button>
					<button class="btn btn--ghost" data-part="wizard-button button button-quiet" type="button" onclick={closeWizard}>Skip</button>
				</div>
			{:else if onboarding.step === 'model'}
				<h1 class="step-title" data-part="wizard-step-title dialog-title title" tabindex="-1">Add a model</h1>
				{#if form.sub === 'url'}
					<p class="step-body" data-part="wizard-step-body">
						Enter an OpenAI-compatible API URL (usually ends in <span class="mono" data-part="wizard-mono">/v1</span>).
					</p>
					<label class="field" data-part="wizard-field form-field">
						<span class="field-label" data-part="wizard-field-label field-label">Server URL</span>
						<input
							class="field-input"
							data-part="wizard-field-input field"
							type="url"
							{...refusedAttrs(whyId, form.listError || undefined)}
							autocomplete="off"
							placeholder="https://api.example.com/v1"
							bind:value={urlInput}
						/>
					</label>
					{#if form.listing}
						<p class="verdict verdict--pending" data-part="wizard-verdict" data-state="pending" role="status">Loading models…</p>
					{:else if form.listError}
						<p class="verdict verdict--bad" data-part="wizard-verdict" data-state="bad" id={whyId} role="alert">{form.listError}</p>
					{/if}
					<LocalServerScan />
					<div class="actions" data-part="wizard-actions actions dialog-actions">
						<button class="btn btn--ghost" data-part="wizard-button button button-quiet" type="button" onclick={backModelStep}>Back</button>
						<button
							class="btn btn--primary"
							data-part="wizard-button button button-primary"
							type="button"
							disabled={urlInput.trim().length === 0 || form.listing}
							onclick={() => setModelUrl(urlInput)}>Continue</button
						>
						{#if isLocalUrl(urlInput)}
							<button
								class="btn btn--ghost"
								data-part="wizard-button button button-quiet"
								type="button"
								disabled={form.listing}
								onclick={() => useModelKeyStep(urlInput)}>Use API key</button
							>
						{/if}
						<button class="btn btn--ghost" data-part="wizard-button button button-quiet" type="button" onclick={nextStep}>Skip for now</button>
					</div>
					{#if form.listError && form.baseUrl}
						<label class="field" data-part="wizard-field form-field">
							<span class="field-label" data-part="wizard-field-label field-label">Or enter model ID manually</span>
							<input
								class="field-input"
								data-part="wizard-field-input field"
								type="text"
								autocomplete="off"
								placeholder="provider/model-name"
								bind:value={manualSlug}
							/>
						</label>
						<div class="actions actions--inline" data-part="wizard-actions actions dialog-actions">
							<button
								class="btn btn--ghost"
								data-part="wizard-button button button-quiet"
								type="button"
								disabled={manualSlug.trim().length === 0}
								onclick={() => pickManualModel(manualSlug)}>Use model ID</button
							>
						</div>
					{/if}
				{:else if form.sub === 'key'}
					<p class="step-body" data-part="wizard-step-body">
						Enter your API key. Stored in your OS keychain and sent only to <span class="mono" data-part="wizard-mono">{form.baseUrl}</span>.
					</p>
					<label class="field" data-part="wizard-field form-field">
						<span class="field-label" data-part="wizard-field-label field-label">API key</span>
						<input
							class="field-input"
							data-part="wizard-field-input field"
							type="password"
							{...refusedAttrs(whyId, form.listError || undefined)}
							autocomplete="off"
							placeholder="sk-…"
							bind:value={form.apiKey}
						/>
					</label>
					{#if form.listing}
						<p class="verdict verdict--pending" data-part="wizard-verdict" data-state="pending" role="status">Loading models…</p>
					{:else if form.listError}
						<p class="verdict verdict--bad" data-part="wizard-verdict" data-state="bad" id={whyId} role="alert">{form.listError}</p>
					{/if}
					<div class="actions" data-part="wizard-actions actions dialog-actions">
						<button class="btn btn--ghost" data-part="wizard-button button button-quiet" type="button" onclick={backModelStep}>Back</button>
						<button
							class="btn btn--primary"
							data-part="wizard-button button button-primary"
							type="button"
							disabled={form.apiKey.trim().length === 0 || form.listing}
							onclick={() => listModels(form.apiKey)}>List models</button
						>
					</div>
					{#if form.listError}
						<label class="field" data-part="wizard-field form-field">
							<span class="field-label" data-part="wizard-field-label field-label">Or enter model ID manually</span>
							<input
								class="field-input"
								data-part="wizard-field-input field"
								type="text"
								autocomplete="off"
								placeholder="provider/model-name"
								bind:value={manualSlug}
							/>
						</label>
						<div class="actions actions--inline" data-part="wizard-actions actions dialog-actions">
							<button
								class="btn btn--ghost"
								data-part="wizard-button button button-quiet"
								type="button"
								disabled={manualSlug.trim().length === 0}
								onclick={() => pickManualModel(manualSlug)}>Use model ID</button
							>
						</div>
					{/if}
				{:else if form.sub === 'pick'}
					<p class="step-body" data-part="wizard-step-body">
						{form.models.length} model{form.models.length === 1 ? '' : 's'} at
						<span class="mono" data-part="wizard-mono">{form.baseUrl}</span>.
					</p>
					{#if form.models.length > 8}
						<input
							class="field-input"
							data-part="wizard-field-input field"
							type="search"
							placeholder="Filter models"
							aria-label="Filter models"
							bind:value={filter}
						/>
					{/if}
					<div class="preset-list model-list" data-part="wizard-preset-list" role="listbox" aria-label="Models">
						{#each shown as row (row.id)}
							<button
								class="preset"
								data-part="wizard-preset option"
								type="button"
								role="option"
								aria-selected={row.id === form.slug}
								onclick={() => pickModel(row)}
							>
								<span class="preset-name mono" data-part="wizard-preset-name">{row.id}</span>
								<span class="preset-meta" data-part="wizard-preset-meta">
									{#if row.context_window}{Math.round(row.context_window / 1000)}k{/if}
									{#if row.input_price !== null && row.input_price !== undefined}
										· {price(row.input_price)} / {price(row.output_price)} per M
									{/if}
								</span>
							</button>
						{/each}
					</div>
					<div class="actions" data-part="wizard-actions actions dialog-actions">
						<button class="btn btn--ghost" data-part="wizard-button button button-quiet" type="button" onclick={backModelStep}>Back</button>
						<input
							class="field-input"
							data-part="wizard-field-input field"
							type="text"
							autocomplete="off"
							placeholder="Or type model ID…"
							aria-label="Manual model ID"
							bind:value={manualSlug}
						/>
						<button
							class="btn btn--ghost"
							data-part="wizard-button button button-quiet"
							type="button"
							disabled={manualSlug.trim().length === 0}
							onclick={() => pickManualModel(manualSlug)}>Use ID</button
						>
					</div>
				{:else if form.sub === 'label'}
					<p class="step-body" data-part="wizard-step-body">
						Name this model for the picker. <span class="mono" data-part="wizard-mono">{form.slug}</span>
					</p>
					<label class="field" data-part="wizard-field form-field">
						<span class="field-label" data-part="wizard-field-label field-label">Label</span>
						<input
							class="field-input field-input--text"
							data-part="wizard-field-input field"
							maxlength="40"
							{...refusedAttrs(whyId, form.addError || undefined)}
							bind:value={labelInput}
						/>
					</label>
					<label class="field" data-part="wizard-field form-field">
						<span class="field-label" data-part="wizard-field-label field-label">Description (optional)</span>
						<input
							class="field-input field-input--text"
							data-part="wizard-field-input field"
							maxlength="120"
							placeholder="General coding and chat"
							bind:value={descriptionInput}
						/>
					</label>
					{#if form.addError}
						<p class="verdict verdict--bad" data-part="wizard-verdict" data-state="bad" id={whyId} role="alert">{form.addError}</p>
					{/if}
					<div class="actions" data-part="wizard-actions actions dialog-actions">
						<button class="btn btn--ghost" data-part="wizard-button button button-quiet" type="button" onclick={backModelStep}>Back</button>
						<button
							class="btn btn--primary"
							data-part="wizard-button button button-primary"
							type="button"
							disabled={labelInput.trim().length === 0 || form.adding}
							onclick={() => addModel(labelInput, descriptionInput)}
							>{form.adding ? 'Saving…' : 'Save model'}</button
						>
					</div>
				{:else}
					<p class="step-body" data-part="wizard-step-body">
						Saved as <strong>{form.label}</strong>. Testing connection:
					</p>
					{#if form.testing}
						<p class="verdict verdict--pending" data-part="wizard-verdict" data-state="pending" role="status">Waiting for a reply…</p>
					{:else if form.test}
						<p
							class="verdict"
							data-part="wizard-verdict"
							class:verdict--ok={form.test.ok}
							class:verdict--bad={!form.test.ok}
							data-state={states({ ok: form.test.ok, bad: !form.test.ok })}
							role={form.test.ok ? 'status' : 'alert'}
						>
							{form.test.ok ? `It replied: “${form.test.reply}”` : form.test.detail}
						</p>
						{#if form.test.leftOut?.length}
							<p class="hint" data-part="wizard-hint hint">
								This model doesn't take {form.test.leftOut.join(', ')}, so TST Desk leaves that out.
							</p>
						{/if}
						{#if form.test.window}<ModelWindow window={form.test.window} />{/if}
					{/if}
					<div class="actions" data-part="wizard-actions actions dialog-actions">
						{#if form.test && !form.test.ok}
							<button class="btn" data-part="wizard-button button" type="button" onclick={testModel}>Try again</button>
						{:else if form.test?.window?.warning}
							<button class="btn" data-part="wizard-button button" type="button" onclick={testModel}>Check again</button>
						{/if}
						<button
							class="btn btn--primary"
							data-part="wizard-button button button-primary"
							type="button"
							disabled={form.testing}
							onclick={() => (onboarding.addOnly ? finish() : nextStep())}
							>Continue</button
						>
					</div>
				{/if}
				{#if form.sub === 'url' && isLocalUrl(urlInput)}
					<p class="hint" data-part="wizard-hint hint">Local servers don't need an API key.</p>
				{/if}
			{:else if onboarding.step === 'workspace'}
				<h1 class="step-title" data-part="wizard-step-title dialog-title title" tabindex="-1">Workspace</h1>
				<p class="step-body" data-part="wizard-step-body">
					Choose the folder the agent will work in.
				</p>
				<div class="actions" data-part="wizard-actions actions dialog-actions">
					<button class="btn btn--ghost" data-part="wizard-button button button-quiet" type="button" onclick={backStep}>Back</button>
					<button class="btn btn--primary" data-part="wizard-button button button-primary" type="button" onclick={pickFolder}>Choose folder…</button>
					<button class="btn btn--ghost" data-part="wizard-button button button-quiet" type="button" onclick={nextStep}>Skip for now</button>
				</div>
			{:else}
				<h1 class="step-title" data-part="wizard-step-title dialog-title title" tabindex="-1">You're set</h1>
				<p class="step-body" data-part="wizard-step-body">
					You're ready to start chatting.
				</p>
				<div class="actions" data-part="wizard-actions actions dialog-actions">
					<button class="btn btn--primary" data-part="wizard-button button button-primary" type="button" onclick={finish}>Start working</button>
				</div>
			{/if}
		</div>
	</div>
{/if}

<style>
	.wizard-overlay {
		position: fixed;
		inset: var(--notice-clear) 0 var(--stop-clear);
		background: var(--color-scrim-soft);
		display: flex;
		align-items: center;
		justify-content: center;
		z-index: var(--z-modal);
	}

	.wizard {
		width: min(34rem, calc(100vw - var(--space-8)));
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-xl);
		box-shadow: var(--shadow-lg);
		padding: var(--space-6);
		display: flex;
		flex-direction: column;
		gap: var(--space-4);
		/* In a short window the card scrolls, with a field reached by Tab kept
		   clear of the buttons that stay at its bottom edge (TD-5537). */
		max-height: calc(100dvh - var(--space-8));
		overflow-y: auto;
		scroll-padding-bottom: var(--space-16);
	}

	.wizard > :global(*) {
		flex-shrink: 0;
	}

	.dots {
		display: flex;
		gap: var(--space-2);
	}

	.dot {
		width: var(--dot-size);
		height: var(--dot-size);
		border-radius: var(--radius-dot);
		background: var(--color-hairline);
	}

	.dot--done {
		background: var(--color-active-mark);
	}

	.step-title {
		margin: 0;
		font-family: var(--font-display);
		font-size: var(--text-xl);
		font-weight: var(--weight-display);
		letter-spacing: var(--tracking-display);
		color: var(--color-ink);
	}

	.step-body {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		line-height: 1.5;
	}

	.mono {
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		user-select: all;
	}

	.field {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
	}

	.field-label {
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-ink-secondary);
	}

	.field-input {
		font-size: var(--text-sm);
		font-family: var(--font-mono);
		padding: var(--space-2) var(--space-3);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-ground);
		color: var(--color-ink);
	}

	.verdict {
		margin: 0;
		font-size: var(--text-xs);
		line-height: 1.4;
		color: var(--color-ink-secondary);
	}

	.verdict--ok {
		color: var(--color-ok);
	}

	.verdict--bad {
		color: var(--color-err);
	}

	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
		justify-content: flex-end;
		position: sticky;
		/* A sticky row stops at the card's padding, which would let the text
		   behind it show below the buttons. */
		bottom: calc(-1 * var(--space-6));
		background: var(--color-lifted);
		/* Room under the buttons at the card's edge, taken back from the gap
		   around them so a card that fits looks as it did. */
		padding-block: var(--space-3);
		margin-block: calc(-1 * var(--space-3));
	}

	/* A second row further down a step scrolls with its field. */
	.actions--inline {
		position: static;
	}

	.btn {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		padding: var(--space-2) var(--space-3);
		border-radius: var(--radius-md);
		border: var(--border-width) solid var(--color-hairline);
		background: var(--color-ground);
		color: var(--color-ink);
		cursor: pointer;
	}

	.btn:disabled {
		opacity: 0.5;
		cursor: default;
	}

	.btn--primary {
		background: var(--color-primary);
		border-color: var(--color-primary);
		color: var(--color-on-primary);
	}

	.btn--primary:hover:not(:disabled) {
		background: var(--color-primary-hover);
	}

	.btn--ghost {
		border-color: transparent;
		background: transparent;
		color: var(--color-ink-secondary);
	}

	.preset-list {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}

	.preset {
		display: flex;
		align-items: center;
		justify-content: space-between;
		padding: var(--space-3);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-ground);
		cursor: pointer;
		text-align: left;
	}

	.preset[aria-selected='true'] {
		border-color: var(--color-active-mark);
	}

	.model-list {
		max-height: 16rem;
		overflow-y: auto;
	}

	.preset-meta {
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		white-space: nowrap;
	}

	.field-input--text {
		font-family: var(--font-sans);
	}

	.hint {
		margin: 0;
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	.preset-name {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
	}

</style>
