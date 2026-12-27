<script lang="ts">
	// Why a turn failed, and the button that fixes it (TD-5530). It sits under
	// the row the turn ended on; the buttons are only there while the chat
	// still ends on that turn. The provider's own words are behind Details.
	import type { FailedTurn } from "../../chat-message";
	import { machineOf } from "../../bridged-id";
	import { chat } from "../../chat-store.svelte.js";
	import { ws } from "../../connection-status.svelte.js";
	import { failureCard, fixLabel, type FailureFix } from "../../error-copy";
	import {
		addFirstModel,
		fix,
		saveKey,
		tryAgain,
		useAnotherModel,
		useBuiltInEngine,
	} from "../../failure-fix.svelte.js";
	import { machineNameFor, sessionMachineUp } from "../../machines.svelte.js";
	import { settings } from "../../settings.svelte.js";
	import CardSign from '../CardSign.svelte';

	let { failure, open }: { failure: FailedTurn; open: boolean } = $props();

	const elsewhere = $derived(
		machineOf(chat.sessionId) === null ? null : (machineNameFor(chat.sessionId) ?? "that computer"),
	);
	const spec = $derived(
		failureCard(failure.code, failure.detail, {
			hasModel: settings.hasModel,
			elsewhere,
			host: failure.host,
		}),
	);
	const keyName = $derived(
		settings.credentials.find((c) => c.id === failure.credential)?.name ?? failure.credential,
	);
	/** Which server and key the call used, as far as the engine said. */
	const used = $derived(
		[
			failure.model && `Model: ${failure.model}`,
			failure.host && `Server: ${failure.host}`,
			keyName && `Key: ${keyName}`,
			failure.code && `Code: ${failure.code}`,
		].filter((part) => part !== ""),
	);
	const away = $derived(ws.state !== "connected" || !sessionMachineUp(chat.sessionId));
	const saving = $derived(fix.step === "key" || fix.step === "engine");

	let typing = $state(false);
	let key = $state("");
	let field: HTMLInputElement | null = $state(null);
	let foot: HTMLElement | null = $state(null);

	// The key field makes the card taller. On a low window that puts it past
	// the edge, so the end of the card comes along.
	$effect(() => {
		if (!typing || !field) return;
		field.focus();
		foot?.scrollIntoView?.({ block: "nearest" });
	});

	function press(what: FailureFix): void {
		if (what === "key") typing = true;
		else if (what === "model") useAnotherModel();
		else if (what === "add") addFirstModel();
		else if (what === "engine") useBuiltInEngine();
		else tryAgain();
	}

	function save(event: SubmitEvent): void {
		event.preventDefault();
		saveKey(key, failure.credential);
		key = "";
	}
</script>

<section class="failure-card" data-part={open ? 'failure-card card card-box' : 'failure-card card'} class:past={!open} data-state={!open ? 'past' : undefined} aria-label={spec.title}>
	{#if open}<CardSign name="error" />{/if}
	<p class="title" data-part="failure-title card-title title">{spec.title}</p>
	{#if open}
		<p class="body" data-part="failure-body">{spec.body}</p>
		{#if typing && spec.fixes.includes("key")}
			<form class="key" data-part="failure-key" onsubmit={save}>
				<label class="field" data-part="failure-field form-field">
					<span data-part="field-label">{keyName ? `New key for ${keyName}` : "New key"}</span>
					<input
						data-part="field"
						bind:this={field}
						bind:value={key}
						type="password"
						autocomplete="off"
						placeholder="Paste API key"
						disabled={saving}
					/>
				</label>
				<button class="fix fix--first" data-part="failure-fix button button-primary" type="submit" disabled={away || saving || key.trim() === ""}>
					{saving ? "Saving…" : "Save and send"}
				</button>
			</form>
		{/if}
		{#if fix.error !== "" && fix.sessionId === chat.sessionId}<p class="error" data-part="failure-error error" role="alert">{fix.error}</p>{/if}
		<div class="fixes" data-part="failure-fixes card-actions actions">
			{#each spec.fixes as what, i (what)}
				{#if !(what === "key" && typing)}
					<button
						class="fix"
						data-part="failure-fix button"
						class:fix--first={i === 0}
						data-state={i === 0 ? 'first' : undefined}
						type="button"
						disabled={away || saving}
						onclick={() => press(what)}>{fixLabel(what, failure.code)}</button
					>
				{/if}
			{/each}
		</div>
	{/if}
	<details data-part="fold" bind:this={foot}>
		<summary data-part="fold-summary">Details</summary>
		<p>{failure.detail}</p>
		{#if used.length > 0}<p class="used" data-part="failure-used">{used.join(" · ")}</p>{/if}
		{#if failure.raw !== ""}<pre>{failure.raw}</pre>{/if}
	</details>
</section>

<style>
	.failure-card {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		margin-top: var(--space-3);
		padding: var(--space-3) var(--space-4);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
	}

	/* Something else happened since: the reason stays, quietly. */
	.past {
		gap: var(--space-1);
		padding: var(--space-2) var(--space-3);
		color: var(--color-ink-secondary);
		background: transparent;
	}

	p {
		margin: 0;
	}

	.title {
		font-weight: var(--weight-semibold);
	}

	.past .title {
		font-weight: var(--weight-normal);
	}

	.body,
	.used,
	details {
		color: var(--color-ink-secondary);
	}

	pre {
		font-family: var(--font-mono);
		font-size: var(--text-xs);
		overflow-wrap: anywhere;
	}

	.fixes {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
	}

	.fix {
		padding: var(--space-2) var(--space-3);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: transparent;
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
		cursor: pointer;
	}

	.fix--first {
		color: var(--color-on-primary);
		background: var(--color-primary);
		border-color: var(--color-primary);
	}

	.fix:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}

	.key {
		display: flex;
		flex-wrap: wrap;
		align-items: flex-end;
		gap: var(--space-2);
	}

	.field {
		display: flex;
		flex: 1 1 14rem;
		flex-direction: column;
		gap: var(--space-1);
		color: var(--color-ink-secondary);
	}

	.field input {
		padding: var(--space-2) var(--space-3);
		font-family: var(--font-sans);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-ground);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-sm);
	}

	.error {
		color: var(--color-warn);
	}

	summary {
		width: fit-content;
		cursor: pointer;
	}

	details p,
	pre {
		margin: var(--space-2) 0 0;
	}

	pre {
		max-height: 12rem;
		overflow: auto;
		white-space: pre-wrap;
	}
</style>
