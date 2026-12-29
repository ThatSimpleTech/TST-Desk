<script lang="ts">
	// Judgment-seam toggles (TD-708/709/710/711, dev build). Every feature
	// defaults off and fails closed; the backend is the worker tier the
	// user already runs — no external judgments API is required.
	import { settings, setJudgments } from '../settings.svelte.js';
	import { isManaged, managedNote } from '../managed';
	import ManagedNote from './ManagedNote.svelte';
	import ManagedScope from './ManagedScope.svelte';
	import SheetGroup from './SheetGroup.svelte';
	// Each switch is named by its title, not its On/Off text (TD-5412, A11Y-06).
	const uid = $props.id();

	/** Stored keys the TypeSafe connector could send. Presence only. */
	let storedCredentials = $derived(settings.credentials.filter((c) => c.stored));
	// TD-5419: set_judgments writes the whole section, so a lock on any of
	// its keys holds every control here.
	let managed = $derived(isManaged(settings.managed, 'judgments'));
</script>

<SheetGroup>
<div class="block" data-part="settings-block group-rows">
	<div class="head" data-part="settings-head group-title">
		<p class="title" data-part="settings-title title">Judgments</p>
		<span class="badge" data-part="settings-badge badge">Dev</span>
	</div>
	<p class="hint" data-part="settings-hint hint">Typed checks using your worker model. Applies to new sessions.</p>
	{#if managed}<ManagedNote text={managedNote(settings.managed)} />{/if}
</div>

<ManagedScope held={managed}>
<div class="row" data-part="settings-row settings-tick">
	<div>
		<p class="title" data-part="settings-title title" id="{uid}-switch-1">Verify actions</p>
		<p class="hint" data-part="settings-hint hint" id="{uid}-switch-1-help">Check computer-use actions against before/after state.</p>
	</div>
	<button
		class="choice"
		data-part="settings-switch switch"
		class:choice--active={settings.judgmentsVerification}
		data-state={settings.judgmentsVerification ? 'on' : 'off'}
		type="button"
		role="switch"
		aria-labelledby="{uid}-switch-1"
		aria-describedby="{uid}-switch-1-help"
		aria-checked={settings.judgmentsVerification}
		onclick={() => setJudgments({ verification: !settings.judgmentsVerification })}
		>{settings.judgmentsVerification ? 'On' : 'Off'}</button
	>
</div>

<div class="row" data-part="settings-row settings-tick">
	<div>
		<p class="title" data-part="settings-title title" id="{uid}-switch-2">Nudge spinning runs</p>
		<p class="hint" data-part="settings-hint hint" id="{uid}-switch-2-help">An unattended run that goes in circles is told to try another way. It goes on.</p>
	</div>
	<button
		class="choice"
		data-part="settings-switch switch"
		class:choice--active={settings.judgmentsSemanticBreaker}
		data-state={settings.judgmentsSemanticBreaker ? 'on' : 'off'}
		type="button"
		role="switch"
		aria-labelledby="{uid}-switch-2"
		aria-describedby="{uid}-switch-2-help"
		aria-checked={settings.judgmentsSemanticBreaker}
		onclick={() => setJudgments({ semanticBreaker: !settings.judgmentsSemanticBreaker })}
		>{settings.judgmentsSemanticBreaker ? 'On' : 'Off'}</button
	>
</div>

<div class="row" data-part="settings-row settings-tick">
	<div>
		<p class="title" data-part="settings-title title" id="{uid}-switch-3">Browser element picker</p>
		<p class="hint" data-part="settings-hint hint" id="{uid}-switch-3-help">Use structured element selection before coordinate clicking.</p>
	</div>
	<button
		class="choice"
		data-part="settings-switch switch"
		class:choice--active={settings.judgmentsCandidateSelection}
		data-state={settings.judgmentsCandidateSelection ? 'on' : 'off'}
		type="button"
		role="switch"
		aria-labelledby="{uid}-switch-3"
		aria-describedby="{uid}-switch-3-help"
		aria-checked={settings.judgmentsCandidateSelection}
		onclick={() => setJudgments({ candidateSelection: !settings.judgmentsCandidateSelection })}
		>{settings.judgmentsCandidateSelection ? 'On' : 'Off'}</button
	>
</div>

<div class="row" data-part="settings-row">
	<div>
		<p class="title" data-part="settings-title title">Judgment backend</p>
		<p class="hint" data-part="settings-hint hint">
			Worker model or TypeSafe Jev API.{#if storedCredentials.length === 0} Add an API key first for TypeSafe Jev.{/if}
		</p>
	</div>
	<div class="seg" data-part="settings-seg choices" role="radiogroup" aria-label="Judgment backend">
		<button
			class="choice"
			data-part="settings-choice choice"
			class:choice--active={settings.judgmentsBackend === 'worker'}
			data-state={settings.judgmentsBackend === 'worker' ? 'active' : undefined}
			type="button"
			role="radio"
			aria-checked={settings.judgmentsBackend === 'worker'}
			onclick={() => setJudgments({ backend: 'worker' })}>Worker model</button
		>
		<button
			class="choice"
			data-part="settings-choice choice"
			class:choice--active={settings.judgmentsBackend === 'typesafe'}
			data-state={settings.judgmentsBackend === 'typesafe' ? 'active' : undefined}
			type="button"
			role="radio"
			aria-checked={settings.judgmentsBackend === 'typesafe'}
			disabled={storedCredentials.length === 0}
			title={storedCredentials.length === 0
				? 'Add a key under API keys first'
				: 'Use the TypeSafe Jev API for judgments'}
			onclick={() => setJudgments({ backend: 'typesafe' })}>TypeSafe Jev</button
		>
	</div>
</div>

{#if settings.judgmentsBackend === 'typesafe'}
	<div class="row" data-part="settings-row">
		<div>
			<p class="title" data-part="settings-title title">TypeSafe key</p>
			<p class="hint" data-part="settings-hint hint">Stored key used for TypeSafe Jev.</p>
		</div>
		<select
			class="field"
			data-part="settings-input field"
			aria-label="TypeSafe key"
			value={settings.judgmentsTypesafeCredential}
			onchange={(event) => setJudgments({ typesafeCredential: event.currentTarget.value })}
		>
			{#each storedCredentials as cred (cred.id)}
				<option value={cred.id}>{cred.name}</option>
			{/each}
		</select>
	</div>
{/if}

<div class="row" data-part="settings-row">
	<div>
		<p class="title" data-part="settings-title title">Confidence threshold</p>
		<p class="hint" data-part="settings-hint hint">Minimum confidence to accept a judgment (default 0.6).</p>
	</div>
	<input
		class="field number"
		data-part="settings-input field"
		type="number"
		min="0"
		max="1"
		step="0.05"
		value={settings.judgmentsConfidenceThreshold}
		aria-label="Confidence threshold"
		onchange={(event) => {
			const value = Number(event.currentTarget.value);
			if (Number.isFinite(value) && value >= 0 && value <= 1) {
				setJudgments({ confidenceThreshold: value });
			}
		}}
	/>
</div>
</ManagedScope>
</SheetGroup>

<style>
	.block {
		margin-bottom: var(--space-4);
	}

	.head {
		display: flex;
		align-items: center;
		gap: var(--space-2);
	}

	.badge {
		font-size: var(--text-xs);
		color: var(--color-ink-muted);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: 0 var(--space-2);
	}

	.row {
		display: flex;
		align-items: flex-start;
		justify-content: space-between;
		gap: var(--space-3);
		margin-top: var(--space-4);
		padding-top: var(--space-4);
		border-top: 1px solid var(--color-hairline);
	}

	.title {
		font-size: var(--text-sm);
		font-weight: var(--weight-medium);
		color: var(--color-ink);
		margin: 0;
	}

	.hint {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: var(--space-1) 0 0;
	}

	.choice {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
		flex-shrink: 0;
	}

	.choice--active {
		color: var(--color-on-selected);
		background: var(--color-selected);
		border-color: var(--color-selected);
	}

	.choice:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}

	.seg {
		display: flex;
		gap: var(--space-2);
		flex-shrink: 0;
	}

	.field {
		width: 5.5rem;
		flex-shrink: 0;
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-sunken);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-1) var(--space-2);
	}

	select.field {
		width: auto;
		min-width: 9rem;
	}
</style>
