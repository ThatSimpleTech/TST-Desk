<script lang="ts">
	// The model picker, built like Claude's: a short model list with a check
	// on the current one, an "Effort" row that opens a submenu (Low to Max),
	// the Fast and Ultracode switches when offered (TD-5176, TD-5195), a "More
	// models" row for the raw routes, and "Teams" (a model per role) only when
	// the config has one. The chip reads "<Model> <Effort>", e.g. "House
	// Medium", then " · Fast" and " · Ultracode" when on. A model is a
	// catalog preset.
	//
	// TD-5172: every row has one job a person can look up. Models show their
	// label with the config's one-line description under it; unlabelled
	// presets stay out of the list (unless current). "Add a model" opens the
	// walkthrough and "How models work" opens docs/models.md. With no model
	// yet, the chip itself reads "Add a model".
	import {
		chipLabel,
		EFFORT_HINT,
		EFFORT_OPTIONS,
		effortLabel,
		groupModels,
		modelLabel,
	} from "../../effort";
	import { MODELS_DOC_URL, openDoc } from "../../docs-links";
	import { openAddModel } from "../../onboarding.svelte.js";
	import ModelRow from "./ModelRow.svelte";
	import { onMount } from "svelte";
	import { askReadiness, watchReadiness } from "../../model-ready.svelte.js";
	import { closeModelPicker, modelPicker, openModelPicker } from "../../model-picker-open.svelte.js";
	import { sectionModels } from "../../model-sections";
	import { session, setEffort, setFast, setUltracode } from "../../session-status.svelte.js";
	import { settings } from "../../settings.svelte.js";

	type View = "main" | "effort" | "more" | "teams";

	const open = $derived(modelPicker.open);
	let chip: HTMLButtonElement | null = $state(null);
	let view = $state<View>("main");

	const current = $derived(session.preset);
	const groups = $derived(
		groupModels(settings.presets, {
			more: settings.morePresets,
			teams: settings.teamPresets,
			labels: settings.presetLabels,
			current,
		}),
	);
	// TD-5236: the main list in sections; the daemon says which each model is in.
	const sections = $derived(sectionModels(groups.main, settings.presetGroups, settings.pickerGroups));

	function close(picked = false): void {
		closeModelPicker(picked);
		view = "main";
	}

	// TD-5240: opening the picker asks the daemon which models can run now.
	onMount(watchReadiness);
	// The menu does not outlive its chip.
	onMount(() => () => closeModelPicker());
	let answered = modelPicker.asked;

	function toggle(): void {
		if (!settings.hasModel) openAddModel();
		else if (open) close();
		else openModelPicker();
	}

	// TD-5530: opened from a failed turn's card too, so the cursor comes along.
	$effect(() => {
		if (modelPicker.asked === answered) return;
		answered = modelPicker.asked;
		askReadiness();
		chip?.focus();
	});

	function addModel(): void {
		openAddModel();
		close();
	}

	function howModelsWork(): void {
		close();
		void openDoc(MODELS_DOC_URL);
	}

	// Close on a click outside or Escape (Escape steps back from a submenu first).
	$effect(() => {
		if (!open) return;
		const onPointerDown = (event: PointerEvent): void => {
			const inside = event
				.composedPath()
				.some((el) => el instanceof HTMLElement && el.classList.contains("picker"));
			if (!inside) close();
		};
		const onKey = (event: KeyboardEvent): void => {
			if (event.key !== "Escape") return;
			// The picker is the layer: the key stops here (TD-5406).
			event.preventDefault();
			if (view === "main") close();
			else view = "main";
		};
		document.addEventListener("pointerdown", onPointerDown);
		document.addEventListener("keydown", onKey);
		return () => {
			document.removeEventListener("pointerdown", onPointerDown);
			document.removeEventListener("keydown", onKey);
		};
	});
</script>

<span class="picker" data-part="model-picker">
	<button
		class="chip"
		data-part="model-chip chip"
		type="button"
		bind:this={chip}
		aria-label="Model and effort"
		aria-haspopup="menu"
		aria-expanded={open}
		onclick={toggle}
	>
		{settings.hasModel ? chipLabel(current, session.effort, settings.presetLabels) : "Add a model"}{#if settings.hasModel && session.fast}<span class="fast-tag" data-part="model-fast-tag badge">{" · Fast"}</span>{/if}{#if settings.hasModel && session.ultracode}<span class="ultracode-tag" data-part="model-ultracode-tag badge">{" · Ultracode"}</span>{/if}{#if settings.hasModel && session.pendingPreset}<span class="pending-tag" data-part="model-pending-tag badge">{` → ${modelLabel(session.pendingPreset, settings.presetLabels)} after this turn`}</span>{/if}
		<span class="caret" data-part="model-caret" aria-hidden="true"></span>
	</button>

	{#if open}
		<div class="menu" data-part="model-menu menu" role="menu" aria-label="Model and effort">
			{#if view === "main"}
				{#each sections as section (section.title)}
					{#if section.title}
						<div class="section" data-part="model-section" role="presentation">{section.title}</div>
					{/if}
					{#each section.names as name (name)}
						<ModelRow {name} onpicked={() => close(true)} />
					{/each}
				{/each}
				<div class="rule" data-part="model-rule" role="separator"></div>
				<button class="item" data-part="model-item menu-item" type="button" role="menuitem" onclick={() => (view = "effort")}>
					<span class="label" data-part="model-label">Effort</span>
					<span class="value" data-part="model-value">{effortLabel(session.effort)}</span>
					<span class="more" data-part="model-more" aria-hidden="true">›</span>
				</button>
				{#if session.fastAvailable}
					<button
						class="item"
						data-part="model-item menu-item"
						type="button"
						role="menuitemcheckbox"
						aria-checked={session.fast}
						onclick={() => setFast(!session.fast)}
					>
						<span class="text" data-part="model-text">
							<span class="label" data-part="model-label">Fast</span>
							{#if session.fastNote}
								<span class="sub" data-part="model-sub">{session.fastNote}</span>
							{/if}
						</span>
						<span class="value" data-part="model-value">{session.fast ? "On" : "Off"}</span>
					</button>
				{/if}
				{#if session.ultracodeAvailable}
					<button
						class="item item--accent"
						data-part="model-item menu-item"
						type="button"
						role="menuitemcheckbox"
						aria-checked={session.ultracode}
						title="Splits big jobs across several workers at once, then checks each result. Works with any effort."
						onclick={() => setUltracode(!session.ultracode)}
					>
						<span class="text" data-part="model-text">
							<span class="label" data-part="model-label">Ultracode</span>
							<!-- Short, so the menu stays as narrow as before on a phone. -->
							<span class="sub" data-part="model-sub">Splits big jobs across workers</span>
						</span>
						<span class="value" data-part="model-value">{session.ultracode ? "On" : "Off"}</span>
					</button>
				{/if}
				{#if groups.more.length > 0}
					<button class="item" data-part="model-item menu-item" type="button" role="menuitem" onclick={() => (view = "more")}>
						<span class="label" data-part="model-label">More models</span>
						<span class="more" data-part="model-more" aria-hidden="true">›</span>
					</button>
				{/if}
				{#if groups.teams.length > 0}
					<button
						class="item"
						data-part="model-item menu-item"
						type="button"
						role="menuitem"
						title="A team gives the planning, doing and checking roles their own models."
						onclick={() => (view = "teams")}
					>
						<span class="label" data-part="model-label">Teams</span>
						<span class="more" data-part="model-more" aria-hidden="true">›</span>
					</button>
				{/if}
				<div class="rule" data-part="model-rule" role="separator"></div>
				<button class="item" data-part="model-item menu-item" type="button" role="menuitem" onclick={addModel}>
					<span class="label" data-part="model-label">Add a model</span>
				</button>
				<button class="item item--link" data-part="model-item menu-item" type="button" role="menuitem" onclick={howModelsWork}>
					<span class="label" data-part="model-label">How models work</span>
				</button>
			{:else if view === "effort"}
				<button class="back" data-part="model-back link-button" type="button" onclick={() => (view = "main")}>‹ Effort</button>
				<p class="hint" data-part="model-hint hint">{EFFORT_HINT}</p>
				{#each EFFORT_OPTIONS as option (option.id)}
					<button
						class="item"
						data-part="model-item menu-item"
						type="button"
						role="menuitemradio"
						aria-checked={option.id === session.effort}
						onclick={() => {
							setEffort(option.id);
							close();
						}}
					>
						<span class="label" data-part="model-label">{option.label}</span>
						{#if option.badge}<span class="badge" data-part="model-badge badge">{option.badge}</span>{/if}
						{#if option.warning}<span class="badge badge--warn" data-part="model-badge badge" data-state="warn">{option.warning}</span>{/if}
						<span class="check" data-part="model-check" aria-hidden="true">{option.id === session.effort ? "✓" : ""}</span>
					</button>
				{/each}
			{:else}
				<button class="back" data-part="model-back link-button" type="button" onclick={() => (view = "main")}>
					‹ {view === "teams" ? "Teams" : "More models"}
				</button>
				{#if view === "teams"}
					<p class="hint" data-part="model-hint hint">Each team gives planning, doing and checking their own models.</p>
				{/if}
				{#each view === "teams" ? groups.teams : groups.more as name (name)}
					<ModelRow {name} onpicked={() => close(true)} />
				{/each}
			{/if}
		</div>
	{/if}
</span>

<style>
	.picker {
		position: relative;
		display: inline-flex;
		min-width: 0;
		max-width: 100%;
	}

	.chip {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		max-width: 100%;
		font-family: var(--font-sans);
		font-size: var(--text-xs);
		font-weight: var(--weight-medium);
		color: var(--color-ink-secondary);
		background: transparent;
		border: none;
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-2);
		cursor: pointer;
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}

	.chip:hover {
		background: var(--color-sunken);
		color: var(--color-ink);
	}

	/* Fast on (TD-5176) and Ultracode on (TD-5195): the chip says so, in the
	   accent the Ultracode row uses. Kept short: a phone-width chip clips. */
	.fast-tag,
	.ultracode-tag {
		color: var(--color-accent);
		font-weight: var(--weight-medium);
	}

	.caret {
		width: 5px;
		height: 5px;
		border-right: 1.5px solid var(--color-ink-muted);
		border-bottom: 1.5px solid var(--color-ink-muted);
		transform: translateY(-1px) rotate(45deg);
	}

	.menu {
		position: absolute;
		bottom: calc(100% + var(--space-1));
		left: 0;
		z-index: 10;
		display: flex;
		flex-direction: column;
		min-width: 15rem;
		max-width: min(22rem, 90vw);
		padding: var(--space-1);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		box-shadow: var(--shadow-md);
	}

	.item,
	.back {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		padding: var(--space-1) var(--space-2);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		text-align: left;
		color: var(--color-ink);
		background: transparent;
		border: none;
		border-radius: var(--radius-sm);
		cursor: pointer;
	}

	.item:hover:not(:disabled),
	.back:hover {
		background: var(--color-sunken);
	}

	.item:focus-visible,
	.back:focus-visible {
		outline: var(--focus-ring);
		outline-offset: -1px;
	}

	.section {
		padding: var(--space-2) var(--space-2) var(--space-1);
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	.pending-tag {
		color: var(--color-ink-muted);
	}

	.item:disabled {
		opacity: 0.45;
		cursor: not-allowed;
	}

	.item--accent .label {
		color: var(--color-accent);
		font-weight: var(--weight-medium);
	}

	.back {
		color: var(--color-ink-secondary);
		font-size: var(--text-xs);
	}

	.label {
		flex: 1;
		min-width: 0;
	}

	.text {
		display: flex;
		flex: 1;
		flex-direction: column;
		min-width: 0;
	}

	.sub {
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.item--link .label {
		color: var(--color-ink-secondary);
	}

	.value,
	.more {
		color: var(--color-ink-muted);
		font-size: var(--text-xs);
	}

	.check {
		width: 1em;
		text-align: center;
		color: var(--color-ink);
	}

	.hint {
		margin: 0;
		padding: var(--space-1) var(--space-2) var(--space-2);
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
	}

	.badge {
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		background: var(--color-sunken);
		border-radius: var(--radius-pill);
		padding: 0 var(--space-2);
		white-space: nowrap;
	}

	.badge--warn {
		color: var(--color-warn);
	}

	.rule {
		height: 1px;
		margin: var(--space-1) 0;
		background: var(--color-hairline);
	}
</style>
