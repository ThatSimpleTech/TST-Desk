<script lang="ts">
	// Settings, Policy: "Run commands in a closed-off space" and the websites that
	// commands reach from there (TD-5592). Only Linux has it; where it can't work, the
	// engine sends why and the switch stays grey.
	import { awaitAnswer, forgetForms, refusalOf } from '../form-refusals.svelte.js';
	import { isManaged, managedNote } from '../managed';
	import { saveClosedSpaceWebsites, setClosedSpace, settings } from '../settings.svelte.js';
	import { websiteNames } from '../website-names';
	import FieldError from './FieldError.svelte';
	import ManagedNote from './ManagedNote.svelte';

	const uid = $props.id();
	const SWITCH = 'closed-space';
	const LIST = 'closed-space:websites';
	const on = $derived(settings.closedSpace === true);
	const managed = $derived(isManaged(settings.managed, 'sandbox.default'));
	const missing = $derived(on ? '' : settings.closedSpaceMissing);
	const refused = $derived(refusalOf(SWITCH).message || undefined);
	const listRefused = $derived(refusalOf(LIST).message || undefined);
	const saved = $derived(settings.closedSpaceWebsites.join('\n'));
	/** What is typed and not saved yet. */
	let draft = $state<string | null>(null);
	const changed = $derived(draft !== null && websiteNames(draft).join('\n') !== saved);

	$effect(() => () => forgetForms(SWITCH));

	function flip(): void {
		const wanted = !on;
		awaitAnswer(setClosedSpace(wanted), {
			form: SWITCH,
			kind: 'set_closed_space',
			fields: [],
			landed: () => settings.closedSpace === wanted,
			saved: () => {},
		});
	}

	function save(): void {
		const names = websiteNames(draft ?? '');
		awaitAnswer(saveClosedSpaceWebsites(names), {
			form: LIST,
			kind: 'set_closed_space',
			fields: [],
			landed: () => settings.closedSpaceWebsites.join('\n') === names.join('\n'),
			saved: () => {
				draft = null;
			},
		});
	}
</script>

<section class="space" data-part="settings-space group-rows" aria-labelledby="{uid}-title">
	<div class="row" data-part="settings-row settings-tick">
		<p class="title" data-part="settings-title title" id="{uid}-title">Run commands in a closed-off space</p>
		<button
			class="choice"
			data-part="settings-switch switch"
			class:choice--active={on}
			data-state={on ? 'on' : 'off'}
			type="button"
			role="switch"
			aria-labelledby="{uid}-title"
			aria-describedby="{uid}-help{missing ? ` ${uid}-missing` : ''}{refused === undefined ? '' : ` ${uid}-refused`}"
			aria-checked={on}
			disabled={managed || missing !== ''}
			onclick={flip}>{on ? 'On' : 'Off'}</button
		>
	</div>
	<FieldError id="{uid}-refused" words={refused} />
	{#if missing}<p class="hint" data-part="settings-hint hint" id="{uid}-missing">{missing}</p>{/if}
	{#if managed}<ManagedNote text={managedNote(settings.managed)} />{/if}
	<p class="hint" data-part="settings-hint hint" id="{uid}-help">
		Most commands of a chat no longer ask. They can change the project, and nothing else on this computer, and
		reach only the websites on the list. What needs more still asks: another website, another folder,
		docker, git push. A token in the environment that TST Desk was started with is passed on to them.
		While a program is still running inside, your own git in a terminal can still be misled by a link it plants in .git.
	</p>
	{#if on}
		<label class="field" data-part="settings-field form-field">
			<span class="field-name" data-part="settings-field-name field-label">Websites, one on each line</span>
			<textarea
				class="input"
				data-part="settings-input field"
				rows="6"
				spellcheck="false"
				autocapitalize="off"
				disabled={isManaged(settings.managed, 'closed_space.websites')}
				aria-describedby="{uid}-list-help{listRefused === undefined ? '' : ` ${uid}-list-refused`}"
				aria-invalid={listRefused !== undefined}
				bind:value={() => draft ?? saved, (typed) => (draft = typed)}
			></textarea>
		</label>
		<FieldError id="{uid}-list-refused" words={listRefused} />
		<p class="hint" data-part="settings-hint hint" id="{uid}-list-help">
			The package registries and GitHub's downloads to begin with. A listed website can also receive data.
		</p>
		{#if changed}
			<div class="actions" data-part="settings-actions actions">
				<button class="save" data-part="settings-button button button-primary" type="button" onclick={save}>Save the list</button>
				<button class="cancel" data-part="settings-button button" type="button" onclick={() => (draft = null)}>Cancel</button>
			</div>
		{/if}
	{/if}
</section>

<style>
	.space {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		margin-top: var(--space-6);
	}

	.row {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
	}

	.title {
		margin: 0;
		font-size: var(--text-sm);
		font-weight: var(--weight-semibold);
		color: var(--color-ink);
	}

	.choice,
	.save,
	.cancel {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.choice:disabled {
		opacity: 0.5;
		cursor: default;
	}

	.choice--active,
	.save {
		color: var(--color-on-selected);
		background: var(--color-selected);
		border-color: var(--color-selected);
	}

	.hint {
		margin: 0;
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.field {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
	}

	.field-name {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
	}

	.input {
		width: 100%;
		box-sizing: border-box;
		resize: vertical;
		font-family: var(--font-mono);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-sunken);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-2);
	}

	.actions {
		display: flex;
		gap: var(--space-2);
	}
</style>
