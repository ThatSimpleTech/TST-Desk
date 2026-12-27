<script lang="ts">
	// Email delivery (TD-3820, TD-4853, TD-4854). SMTP keeps the password in
	// the keychain. Microsoft and Google sign-in store tokens there too; this
	// form never sees them. The Google client secret is typed here and stored
	// the same way. SMTP fields stay in component state when that method is hidden.
	// A typed password stays until the keychain has it, and a refusal is
	// explained beside the field (TD-5537).
	import { onDestroy } from 'svelte';
	import { refusedAttrs } from '../field-error';
	import {
		awaitAnswer,
		forgetForms,
		NOT_A_WHOLE_NUMBER,
		refusalOf,
		showRefusal,
	} from '../form-refusals.svelte.js';
	import {
		connectGoogle,
		connectMicrosoft,
		disconnectGoogle,
		disconnectMicrosoft,
		saveEmailNotify,
		sendTestEmail,
		settings,
	} from '../settings.svelte.js';
	import { isManaged, managedNote } from '../managed';
	import FieldError from './FieldError.svelte';
	import ManagedNote from './ManagedNote.svelte';
	// Each switch is named by its title, not its On/Off text (TD-5412, A11Y-06).
	const uid = $props.id();

	const OFF =
		'Microsoft sign-in is off until config.yaml sets connectors.microsoft.client_id. Register a public client with no secret, allow a loopback redirect on 127.0.0.1, grant offline_access, Mail.Send, and User.Read, and paste the client id. Hosts are connectors.microsoft.login_host and connectors.microsoft.graph_host. Tenant defaults to common.';

	// Same sentence as the daemon's OFF_MESSAGE. Shown when the client id is
	// empty, in place of the daemon message, so a planted secret cannot appear.
	const GOOGLE_OFF =
		'Google sign-in is off until config.yaml sets connectors.google.client_id. Create an OAuth client of type Desktop app, allow a loopback redirect on 127.0.0.1, grant https://www.googleapis.com/auth/gmail.send plus openid and email, paste the client id into config, and enter the client secret in Settings. The secret is not a confidential credential for a desktop client, but it still lives in the keychain, not in this file. Hosts are connectors.google.auth_host, connectors.google.token_host, connectors.google.userinfo_host, and connectors.google.gmail_host.';

	let enabled = $state(false);
	let method = $state<'smtp' | 'microsoft' | 'google'>('smtp');
	let host = $state('');
	let port = $state('587');
	let security = $state<'starttls' | 'tls'>('starttls');
	let username = $state('');
	let fromAddress = $state('');
	let password = $state('');
	let clientSecret = $state('');
	let testTo = $state('');
	// TD-5419: the daemon refuses set_email_notify once notify.email is pinned.
	const managed = $derived(isManaged(settings.managed, 'notify.email'));

	// Copy the daemon's form. The password field stays local: a later
	// setup_state must not put a secret back into the input.
	$effect(() => {
		enabled = settings.emailEnabled;
		method = settings.emailMethod;
		host = settings.emailHost;
		port = String(settings.emailPort);
		security = settings.emailSecurity;
		username = settings.emailUsername;
		fromAddress = settings.emailFrom;
	});

	const signedIn = $derived(
		settings.microsoftAccount ? `Signed in as ${settings.microsoftAccount}` : 'Connected',
	);
	const googleSignedIn = $derived(
		settings.googleAccount ? `Signed in as ${settings.googleAccount}` : 'Connected',
	);

	const refused = $derived(refusalOf('email'));
	onDestroy(() => forgetForms('email'));

	/** The fields on screen for *method*; a reason for another one gets a line. */
	const shown = $derived(
		method === 'smtp'
			? ['host', 'port', 'username', 'from_address', 'password']
			: method === 'google'
				? ['from_address', 'google_client_secret']
				: ['from_address'],
	);

	function save(): void {
		const parsed = Number(port);
		if (method === 'smtp' && (port.trim() === '' || !Number.isInteger(parsed))) {
			showRefusal('email', { fields: { port: NOT_A_WHOLE_NUMBER } });
			return;
		}
		const form = {
			enabled,
			method,
			host: host.trim(),
			// Off SMTP the port isn't on screen, so it can't be corrected here.
			port: Number.isInteger(parsed) ? parsed : settings.emailPort,
			security,
			username: username.trim(),
			from_address: fromAddress.trim(),
			password: password === '' ? null : password,
			googleClientSecret: clientSecret === '' ? null : clientSecret,
		};
		awaitAnswer(saveEmailNotify(form), {
			form: 'email',
			kind: 'set_email_notify',
			fields: shown,
			landed: () =>
				settings.emailEnabled === form.enabled &&
				settings.emailMethod === form.method &&
				settings.emailHost === form.host &&
				settings.emailPort === form.port &&
				settings.emailSecurity === form.security &&
				settings.emailUsername === form.username &&
				settings.emailFrom === form.from_address &&
				(form.password === null || settings.emailPasswordStored) &&
				(form.googleClientSecret === null || settings.googleClientSecretStored),
			saved: () => {
				password = '';
				clientSecret = '';
			},
		});
	}

	function sendTest(): void {
		sendTestEmail(testTo.trim());
	}
</script>

<p class="hint">
	Email reports from scheduled jobs, and an alert to your own mailbox when work pauses or needs
	you. Credentials are stored in the OS keychain.
	{#if method === 'smtp' && settings.emailPasswordStored}
		Leave password blank to keep the stored one.
	{:else if method === 'google' && settings.googleClientSecretStored}
		Leave client secret blank to keep the stored one.
	{/if}
</p>

<div class="keep">
	<p class="keep-title" id="{uid}-switch-1">Email enabled</p>
	<button
		class="choice"
		class:choice--active={enabled}
		type="button"
		role="switch"
		aria-labelledby="{uid}-switch-1"
		aria-checked={enabled}
		onclick={() => (enabled = !enabled)}>{enabled ? 'On' : 'Off'}</button
	>
</div>

<div class="keep">
	<p class="keep-title">Method</p>
	<div class="choices">
		<button
			class="choice"
			class:choice--active={method === 'smtp'}
			type="button"
			onclick={() => (method = 'smtp')}>SMTP</button
		>
		{#if settings.microsoftEnabled}
			<button
				class="choice"
				class:choice--active={method === 'microsoft'}
				type="button"
				onclick={() => (method = 'microsoft')}>Microsoft</button
			>
		{/if}
		{#if settings.googleEnabled}
			<button
				class="choice"
				class:choice--active={method === 'google'}
				type="button"
				onclick={() => (method = 'google')}>Google</button
			>
		{/if}
	</div>
</div>

{#if !settings.microsoftEnabled || !settings.googleEnabled}
	<details class="setup-fold">
		<summary class="setup-summary">OAuth setup (Microsoft / Google)</summary>
		{#if !settings.microsoftEnabled}
			<p class="hint">{OFF}</p>
		{/if}
		{#if !settings.googleEnabled}
			<p class="hint">{GOOGLE_OFF}</p>
		{/if}
	</details>
{/if}

{#if method === 'smtp'}
	<label class="field">
		<span class="field-name">Host</span>
		<input
			class="input"
			type="text"
			{...refusedAttrs(`${uid}-host`, refused.fields.host)}
			bind:value={host}
			placeholder="smtp.example.com"
		/>
	</label>
	<FieldError id="{uid}-host" words={refused.fields.host} />
	<label class="field">
		<span class="field-name">Port</span>
		<input
			class="input"
			type="text"
			{...refusedAttrs(`${uid}-port`, refused.fields.port)}
			bind:value={port}
		/>
	</label>
	<FieldError id="{uid}-port" words={refused.fields.port} />
	<label class="field">
		<span class="field-name">Security</span>
		<select class="input" bind:value={security}>
			<option value="starttls">STARTTLS</option>
			<option value="tls">TLS</option>
		</select>
	</label>
	<label class="field">
		<span class="field-name">Username</span>
		<input
			class="input"
			type="text"
			{...refusedAttrs(`${uid}-username`, refused.fields.username)}
			bind:value={username}
		/>
	</label>
	<FieldError id="{uid}-username" words={refused.fields.username} />
{/if}

<label class="field">
	<span class="field-name">From</span>
	<input
		class="input"
		type="text"
		{...refusedAttrs(`${uid}-from`, refused.fields.from_address)}
		bind:value={fromAddress}
		placeholder="desk@example.com"
	/>
</label>
<FieldError id="{uid}-from" words={refused.fields.from_address} />

{#if method === 'smtp'}
	<label class="field">
		<span class="field-name">Password</span>
		<input
			class="input"
			type="password"
			{...refusedAttrs(`${uid}-password`, refused.fields.password)}
			bind:value={password}
			autocomplete="new-password"
			placeholder={settings.emailPasswordStored ? 'Stored in the keychain' : 'Keychain only'}
		/>
	</label>
	<FieldError id="{uid}-password" words={refused.fields.password} />
{:else if method === 'microsoft' && settings.microsoftEnabled}
	{#if settings.microsoftMessage}
		<p class="hint">{settings.microsoftMessage}</p>
	{/if}
	{#if settings.microsoftPhase === 'connected'}
		<p class="ok">{signedIn}</p>
	{/if}
	<div class="actions">
		{#if settings.microsoftPhase !== 'connected'}
			<button class="btn" type="button" onclick={connectMicrosoft}>Sign in with Microsoft</button>
		{/if}
		{#if settings.microsoftConnected || settings.microsoftPhase === 'pending'}
			<button class="btn btn--quiet" type="button" onclick={disconnectMicrosoft}>Disconnect</button>
		{/if}
	</div>
{:else if method === 'google' && settings.googleEnabled}
	<label class="field">
		<span class="field-name">Client secret</span>
		<input
			class="input"
			type="password"
			{...refusedAttrs(`${uid}-client-secret`, refused.fields.google_client_secret)}
			bind:value={clientSecret}
			autocomplete="new-password"
			placeholder={settings.googleClientSecretStored ? 'Stored in the keychain' : 'Keychain only'}
		/>
	</label>
	<FieldError id="{uid}-client-secret" words={refused.fields.google_client_secret} />
	{#if settings.googleMessage}
		<p class="hint">{settings.googleMessage}</p>
	{/if}
	{#if settings.googlePhase === 'connected'}
		<p class="ok">{googleSignedIn}</p>
	{/if}
	<div class="actions">
		{#if settings.googlePhase !== 'connected'}
			<button class="btn" type="button" onclick={connectGoogle}>Sign in with Google</button>
		{/if}
		{#if settings.googleConnected || settings.googlePhase === 'pending'}
			<button class="btn btn--quiet" type="button" onclick={disconnectGoogle}>Disconnect</button>
		{/if}
	</div>
{/if}

{#if managed}<ManagedNote text={managedNote(settings.managed)} />{/if}
<FieldError id="{uid}-refused" words={refused.message || undefined} />
<div class="actions">
	<button class="btn" type="button" disabled={managed} onclick={save}>Save</button>
</div>

<label class="field">
	<span class="field-name">Test to</span>
	<input class="input" type="email" bind:value={testTo} placeholder="owner@example.com" />
</label>
<div class="actions">
	<button class="btn" type="button" onclick={sendTest}>Send test email</button>
</div>
{#if settings.emailTestOk === true}
	<p class="ok">{settings.emailTestMessage}</p>
{:else if settings.emailTestOk === false}
	<p class="error" role="alert">{settings.emailTestErrorClass}: {settings.emailTestMessage}</p>
{/if}

<style>
	.hint {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		margin: 0 0 var(--space-3);
	}

	.keep {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
		margin-top: var(--space-3);
	}

	.keep-title {
		font-size: var(--text-sm);
		color: var(--color-ink);
		margin: 0;
	}

	.choices {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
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

	.input {
		font-family: var(--font-mono);
		font-size: var(--text-sm);
		color: var(--color-ink);
		background: var(--color-ground);
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-sm);
		padding: var(--space-2);
	}

	.choice {
		font-size: var(--text-sm);
		color: var(--color-ink-secondary);
		background: transparent;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-full);
		padding: var(--space-1) var(--space-3);
		cursor: pointer;
	}

	.choice--active {
		color: var(--color-on-accent);
		background: var(--color-accent);
		border-color: var(--color-accent);
	}

	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: var(--space-2);
		margin-top: var(--space-3);
	}

	.btn {
		font-size: var(--text-sm);
		color: var(--color-on-accent);
		background: var(--color-accent);
		border: 0;
		border-radius: var(--radius-sm);
		padding: var(--space-2) var(--space-3);
		cursor: pointer;
	}

	.btn--quiet {
		color: var(--color-ink);
		background: var(--color-ground);
		border: 1px solid var(--color-hairline);
	}

	.ok {
		font-size: var(--text-sm);
		color: var(--color-ok);
		margin: var(--space-3) 0 0;
	}

	.error {
		font-size: var(--text-sm);
		color: var(--color-err);
		margin: var(--space-3) 0 0;
	}

	.setup-fold {
		margin-top: var(--space-3);
	}

	.setup-summary {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
		cursor: pointer;
	}
</style>
