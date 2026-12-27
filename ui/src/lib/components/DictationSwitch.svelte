<script lang="ts">
	// The dictation switch (TD-5538). It sets `speech.enabled` in config.yaml,
	// which the microphone in the message box reads. Dictation also needs a
	// server that turns speech into text, and none ships with the app, so the
	// words under the switch say when that is missing and where it is set.
	import { configEditor } from '../config-editor.svelte.js';
	import { awaitAnswer, forgetForms, refusalOf } from '../form-refusals.svelte.js';
	import { setSection, settings, setVoice } from '../settings.svelte.js';
	import FieldError from './FieldError.svelte';

	const uid = $props.id();
	const FORM = 'dictation';
	const refused = $derived(refusalOf(FORM).message || undefined);

	$effect(() => () => forgetForms(FORM));

	function flip(): void {
		const wanted = !settings.voiceEnabled;
		awaitAnswer(setVoice(wanted), {
			form: FORM,
			kind: 'set_voice',
			fields: [],
			landed: () => settings.voiceEnabled === wanted,
			saved: () => {},
		});
	}

	function openServerSetting(): void {
		configEditor.query = 'speech';
		setSection('config');
	}
</script>

<div class="row" data-part="settings-row settings-tick">
	<p class="title" data-part="settings-title title" id="{uid}-title">Hold-to-talk dictation</p>
	<button
		class="choice"
		data-part="settings-switch switch"
		class:choice--active={settings.voiceEnabled}
		data-state={settings.voiceEnabled ? 'on' : 'off'}
		type="button"
		role="switch"
		aria-labelledby="{uid}-title"
		aria-describedby="{uid}-help{refused === undefined ? '' : ` ${uid}-refused`}"
		aria-checked={settings.voiceEnabled}
		onclick={flip}>{settings.voiceEnabled ? 'On' : 'Off'}</button
	>
</div>
<FieldError id="{uid}-refused" words={refused} />
<p class="hint" data-part="settings-hint hint" id="{uid}-help">
	{#if settings.voiceHasEndpoint}
		Hold the mic button in the composer to dictate text.
	{:else}
		Puts a mic button in the composer. It needs a server that turns speech into text, and none is set
		yet: put its address in speech.base_url.
	{/if}
</p>
{#if !settings.voiceHasEndpoint}
	<button class="link" data-part="settings-link link-button" type="button" onclick={openServerSetting}>Set the server</button>
{/if}

<style>
	.row {
		display: flex;
		align-items: center;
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

	.choice {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-pill);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.choice--active {
		color: var(--color-on-selected);
		background: var(--color-selected);
		border-color: var(--color-selected);
	}

	.hint {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: var(--space-3) 0 0;
	}

	.link {
		margin-top: var(--space-2);
		padding: 0;
		font-size: var(--text-sm);
		color: var(--color-link);
		background: transparent;
		border: 0;
		text-decoration: underline;
		cursor: pointer;
	}
</style>
