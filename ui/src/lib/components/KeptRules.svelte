<script lang="ts">
	// What the user said once and holds for the whole chat (TD-5597), each in
	// their own words, whole. The agent files them; here they are reworded and
	// removed. The daemon answers with the new list, or says why not.
	import { sendToDaemon } from '../connection-status.svelte.js';
	import { composing } from '../ime';
	import type { KeptRules } from '../task-list-store.svelte.js';
	import Icon from './Icon.svelte';

	let { sessionId, kept }: { sessionId: string; kept: KeptRules } = $props();

	/** The rule being reworded. Its form goes once the list no longer has it. */
	let editing: string | null = $state(null);
	let draft = $state('');
	const worded = $derived(draft.trim().replace(/\s+/g, ' '));

	function edit(rule: string): void {
		draft = rule;
		editing = rule;
	}

	function save(): void {
		if (editing === null || worded === '') return;
		if (worded === editing) editing = null;
		else sendToDaemon({ type: 'edit_rule', session_id: sessionId, text: editing, new_text: worded });
	}

	function onkeydown(e: KeyboardEvent): void {
		if (composing(e)) return;
		if (e.key === 'Enter' && !e.shiftKey) {
			e.preventDefault();
			save();
		}
		if (e.key === 'Escape') {
			e.preventDefault(); // the edit box is the layer (TD-5406)
			editing = null;
		}
	}
</script>

<section class="kept" data-part="plan-native plan-rules" aria-label="You asked for">
	<p class="head" data-part="plan-progress">You asked for</p>
	{#if kept.rules.length > 0}
		<ul class="rules" data-part="plan-rules-list list">
			{#each kept.rules as rule, i (i)}
				<li class="rule" data-part="plan-rule row">
					{#if editing === rule}
						<textarea
							class="edit"
							data-part="plan-rule-edit field"
							aria-label="Reword this"
							rows="3"
							bind:value={draft}
							{onkeydown}
						></textarea>
						<div class="actions" data-part="plan-rule-actions actions">
							<button class="save" data-part="plan-rule-save plan-go button button-primary" type="button" disabled={worded === ''} onclick={save}>Save</button>
							<button class="cancel" data-part="plan-rule-cancel button" type="button" onclick={() => (editing = null)}>Cancel</button>
						</div>
					{:else}
						<span class="text" data-part="plan-rule-text">{rule}</span>
						<button class="act" data-part="plan-rule-act icon-button" type="button" title="Edit" aria-label={`Edit: ${rule}`} onclick={() => edit(rule)}>
							<Icon name="pencil" size={14} />
						</button>
						<button
							class="act"
							data-part="plan-rule-act icon-button"
							type="button"
							title="Remove"
							aria-label={`Remove: ${rule}`}
							onclick={() => sendToDaemon({ type: 'remove_rule', session_id: sessionId, text: rule })}
						>
							<Icon name="x" size={14} />
						</button>
					{/if}
				</li>
			{/each}
		</ul>
	{/if}
	{#each kept.takenBack as rule, i (i)}
		<p class="back" data-part="plan-rule-back">Taken back by the agent: {rule}</p>
	{/each}
</section>

<style>
	.kept {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		font-size: var(--text-sm);
	}
	.head,
	.back {
		margin: 0;
		color: var(--color-ink-muted);
		overflow-wrap: anywhere;
	}
	.rules {
		margin: 0;
		padding: 0;
		list-style: none;
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
	}
	.rule {
		display: flex;
		flex-wrap: wrap;
		align-items: flex-start;
		gap: var(--space-1);
	}
	/* One line stands level with its buttons; beside more lines they are at the first. */
	.text {
		flex: 1;
		align-self: center;
		min-width: 0;
		overflow-wrap: anywhere;
	}
	.edit {
		box-sizing: border-box;
		width: 100%;
		padding: 6px 8px;
		background: var(--color-lifted);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-md);
		color: inherit;
		font: inherit;
		resize: vertical;
	}
	.actions {
		display: flex;
		gap: var(--space-2);
	}
	.act {
		display: inline-flex;
		flex: none;
		padding: var(--space-1);
		background: transparent;
		border: 0;
		border-radius: var(--radius-md);
		color: var(--color-ink-muted);
		cursor: pointer;
	}
	.act:hover {
		background: var(--color-lifted);
		color: var(--color-ink);
	}
	.save,
	.cancel {
		border: 0;
		border-radius: var(--radius-md);
		padding: 6px 10px;
		font: inherit;
		cursor: pointer;
	}
	.save {
		background: var(--color-primary);
		color: var(--color-on-primary);
	}
	.save:disabled {
		opacity: 0.5;
		cursor: default;
	}
	.cancel {
		background: transparent;
		color: var(--color-ink-secondary);
	}
	/* A finger needs more than the size of the drawing. */
	@media (pointer: coarse) {
		.act {
			min-width: 44px;
			min-height: 44px;
			align-items: center;
			justify-content: center;
		}
		.save,
		.cancel {
			min-height: 44px;
		}
	}
</style>
