<script lang="ts">
	import { onMount } from "svelte";
	import { onEvent, sendToDaemon } from "../connection-status.svelte.js";
	import { openExternal } from "../external-link";
	import { grok } from "../grok.svelte.js";
	import { settings, setEngine } from "../settings.svelte.js";
	import GrokOnPicker from "./GrokOnPicker.svelte";
	import ManagedNote from "./ManagedNote.svelte";
	import { isManaged, managedNote } from "../managed";
	import SheetGroup from "./SheetGroup.svelte";

	let managed = $derived(isManaged(settings.managed, "engine.kind"));

	const INSTALL_PAGE = "https://docs.x.ai/build/overview";

	/** TD-5536: without the program, choosing it only makes new chats fail, so
	 *  the choice waits. One made while it was here stays, to be changed. */
	let held = $derived(!settings.grokAvailable && settings.engine !== "grok");

	/** `asked`: "Check again" waits for the engine. `missing`: it looked. */
	let check = $state<"asked" | "missing" | null>(null);

	onMount(() =>
		onEvent((event) => {
			if (event.type === "setup_state" && check === "asked") check = "missing";
		}),
	);

	function checkAgain(): void {
		if (sendToDaemon({ type: "get_setup_state" })) check = "asked";
	}

	function openInstallPage(event: MouseEvent): void {
		event.preventDefault();
		void openExternal(INSTALL_PAGE);
	}

	const ENGINES = [
		{
			kind: "native" as const,
			label: "TST native",
			blurb: "Built-in agent loop using your configured models and keys.",
		},
		{
			kind: "grok" as const,
			label: "Grok Build",
			blurb: "Runs your local grok CLI as the engine.",
		},
	];
</script>

<p class="hint" data-part="settings-hint hint">Applies to new sessions.</p>

<SheetGroup title="Agent engine">
<div class="choices" data-part="settings-choices choices" role="radiogroup" aria-label="Agent engine">
	{#each ENGINES as option (option.kind)}
		<button
			class="choice"
			data-part="settings-choice choice"
			class:choice--active={settings.engine === option.kind}
			data-state={settings.engine === option.kind ? 'active' : undefined}
			type="button"
			role="radio"
			aria-checked={settings.engine === option.kind}
			disabled={settings.savingEngine || managed || (option.kind === "grok" && held)}
			onclick={() => setEngine(option.kind)}
		>
			<span class="choice-label" data-part="settings-choice-label">{option.label}</span>
			<span class="choice-blurb" data-part="settings-choice-blurb">{option.blurb}</span>
		</button>
	{/each}
</div>
{#if managed}<ManagedNote text={managedNote(settings.managed)} />{/if}

{#if !settings.grokAvailable}
	<div class="missing" data-part="settings-missing group-rows">
		<p class="hint" data-part="settings-hint hint" class:warn={!held} data-state={!held ? 'warn' : undefined}>
			Grok Build is not on this computer.
			<a href={INSTALL_PAGE} onclick={openInstallPage}>Install Grok Build</a>, run
			<code>grok login</code>, then check again.
		</p>
		<button class="btn" data-part="settings-button button" type="button" disabled={check === "asked"} onclick={checkAgain}>Check again</button>
		{#if check === "missing"}<span class="hint" data-part="settings-hint hint" role="status">Still not found.</span>{/if}
	</div>
{:else if settings.engine === "grok"}
	<p class="hint" data-part="settings-hint hint">Grok CLI is ready for new sessions.</p>
{/if}
</SheetGroup>

<SheetGroup>
<GrokOnPicker />
</SheetGroup>

{#if grok.extensions.length > 0}
	<SheetGroup>
	<h2 class="sub" data-part="settings-sub title group-title">Grok CLI extensions</h2>
	<ul class="ext" data-part="settings-ext list">
		{#each grok.extensions as item (item.kind + item.name)}
			<li>
				<span class="kind" data-part="settings-kind">{item.kind}</span>
				<strong>{item.name}</strong>
				{#if item.detail}
					<span class="detail" data-part="settings-detail">{item.detail}</span>
				{/if}
			</li>
		{/each}
	</ul>
	</SheetGroup>
{/if}

{#if grok.sessions.length > 0}
	<SheetGroup>
	<h2 class="sub" data-part="settings-sub title group-title">Grok TUI sessions</h2>
	<ul class="ext" data-part="settings-ext list">
		{#each grok.sessions as row (row.id)}
			<li>
				<strong>{row.title}</strong>
				<span class="detail" data-part="settings-detail">{row.id.slice(0, 8)} {row.cwd}</span>
			</li>
		{/each}
	</ul>
	</SheetGroup>
{/if}

<style>
	.hint {
		font-size: var(--text-sm);
		color: var(--color-ink-muted);
		margin: 0 0 var(--space-4);
		line-height: var(--leading-normal);
	}
	.hint.warn {
		color: var(--color-err);
	}
	.choices {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
	}
	.choice {
		text-align: left;
		padding: var(--space-3);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-lifted);
		color: inherit;
		cursor: pointer;
	}
	.choice--active {
		border-color: var(--color-selected);
	}
	.choice:disabled {
		opacity: 0.6;
		cursor: not-allowed;
	}
	.missing {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: var(--space-2) var(--space-3);
		margin: var(--space-3) 0 var(--space-4);
	}
	.missing .hint {
		margin: 0;
	}
	.missing p {
		flex-basis: 100%;
	}
	.missing a {
		color: var(--color-link);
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
	.btn:hover:not(:disabled) {
		border-color: var(--color-control-hover);
	}
	.btn:disabled {
		opacity: 0.6;
		cursor: default;
	}
	.choice-label {
		display: block;
		font-weight: var(--weight-semibold);
	}
	.choice-blurb {
		display: block;
		margin-top: var(--space-1);
		font-size: var(--text-sm);
		color: var(--color-ink-muted);
	}
	code {
		font-family: var(--font-mono);
		font-size: 0.9em;
	}
	.sub {
		font-size: var(--text-sm);
		margin: var(--space-4) 0 var(--space-2);
	}
	.ext {
		list-style: none;
		padding: 0;
		margin: 0;
		font-size: var(--text-sm);
	}
	.ext li {
		display: flex;
		gap: var(--space-2);
		padding: var(--space-1) 0;
		flex-wrap: wrap;
	}
	.kind {
		text-transform: var(--label-case);
		color: var(--color-ink-muted);
		font-size: var(--text-xs);
		min-width: 3.5rem;
	}
	.detail {
		color: var(--color-ink-muted);
	}
</style>
