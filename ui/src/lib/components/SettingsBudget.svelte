<script lang="ts">
	// Workspace spend budget. Without one a chat has no limit, and the title
	// bar shows none. Saving a number here writes caps.spend_usd and is what
	// the title bar prints as "of $…".
	import { sendToDaemon } from "../connection-status.svelte.js";
	import { session } from "../session-status.svelte.js";
	import { onDestroy } from "svelte";
	import { refusedAttrs } from "../field-error";
	import { awaitAnswer, clearRefusal, forgetForms, refusalOf } from "../form-refusals.svelte.js";
	import FieldError from "./FieldError.svelte";
	import SheetGroup from "./SheetGroup.svelte";

	const uid = $props.id();
	const refused = $derived(refusalOf("budget"));
	onDestroy(() => forgetForms("budget"));

	let draft = $state("");
	let seeded = $state("");

	$effect(() => {
		const key = `${session.sessionId}|${session.spendConfigured}|${session.boundary?.spend_usd ?? ""}`;
		if (key === seeded) return;
		seeded = key;
		draft =
			session.spendConfigured && session.boundary !== null && session.boundary.spend_usd !== null
				? String(session.boundary.spend_usd)
				: "";
	});

	let error = $state<string | null>(null);
	const words = $derived(error ?? refused.fields.spend_usd ?? (refused.message || undefined));

	function save(amount: number | null): void {
		if (session.sessionId === null) return;
		error = null;
		clearRefusal("budget");
		if (amount !== null && (!Number.isFinite(amount) || amount < 0)) {
			error = "Enter a dollar amount, or leave it blank for no budget.";
			return;
		}
		const sent = sendToDaemon({
			type: "set_spend_cap",
			session_id: session.sessionId,
			spend_usd: amount,
		});
		awaitAnswer(sent, {
			form: "budget",
			kind: "set_spend_cap",
			fields: ["spend_usd"],
			landed: () => (session.boundary?.spend_usd ?? null) === amount,
			// The amount is the setting itself, so it stays in the field.
			saved: () => {},
		});
	}

	function commit(): void {
		const trimmed = draft.trim();
		if (trimmed === "") {
			save(null);
			return;
		}
		save(Number(trimmed));
	}
</script>

{#if session.sessionId === null}
	<p class="hint" data-part="settings-hint hint">Open a workspace to set its budget.</p>
{:else}
	<SheetGroup title="This chat">
	<p class="hint" data-part="settings-hint hint">Optional session spend limit. Leave blank for unlimited.</p>
	<label class="field" data-part="settings-field form-field">
		<span class="field-name" data-part="settings-field-name field-label">Spend</span>
		<input
			class="input"
			data-part="settings-input field"
			type="text"
			inputmode="decimal"
			placeholder="Unlimited"
			{...refusedAttrs(`${uid}-refused`, words)}
			bind:value={draft}
			onkeydown={(e) => {
				if (e.key === "Enter") commit();
			}}
		/>
	</label>
	<FieldError id="{uid}-refused" {words} />
	<div class="actions" data-part="settings-actions actions">
		<button class="save" data-part="settings-save button button-primary" type="button" onclick={commit}>Save</button>
		{#if session.spendConfigured || (session.boundary !== null && session.boundary.spend_usd !== null)}
			<button class="clear" data-part="settings-clear button" type="button" onclick={() => save(null)}>Clear</button>
		{/if}
	</div>
	</SheetGroup>
{/if}

<style>
	.hint {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: 0;
	}

	.field {
		display: grid;
		grid-template-columns: 6rem 1fr;
		align-items: center;
		gap: var(--space-3);
		margin-top: var(--space-4);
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
		gap: var(--space-2);
		margin-top: var(--space-3);
	}

	.save,
	.clear {
		font-size: var(--text-sm);
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.save {
		color: var(--color-on-primary);
		background: var(--color-primary);
		border: none;
	}

	.clear {
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
	}
</style>
