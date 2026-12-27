<script lang="ts">
	// Title bar (TD-1006): the workspace picker and the facts about the open
	// chat. The picker and the facts own their markup and styles; what stays
	// here is the row itself.
	// Modern (TD-5567) has the chat's name here instead, and the picker and the
	// facts at the foot of the window (FootLine).
	import { session } from '../session-status.svelte.js';
	import { look } from '../looks/store.svelte.js';
	import { rowTitleFull, sessions } from '../sessions.svelte.js';
	import Facts from './Facts.svelte';
	import WorkspacePicker from './WorkspacePicker.svelte';

	interface Props {
		/** Directory picker, injectable for tests. Defaults to the Tauri dialog plugin. */
		pickDirectory?: () => Promise<string | null>;
	}
	let { pickDirectory }: Props = $props();

	let chatName = $derived.by(() => {
		const row = sessions.rows.find((r) => r.sessionId === session.sessionId);
		return row === undefined ? null : rowTitleFull(row);
	});
</script>

{#if look.current === 'modern'}
	{#if chatName !== null}<span class="chat-name" data-part="header-chat" title={chatName}>{chatName}</span>{/if}
{:else}
	<div class="titlebar" data-part="facts">
		<WorkspacePicker {pickDirectory} />
		<Facts />
	</div>
{/if}

<style>
	.chat-name {
		min-width: 0;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.titlebar {
		display: flex;
		align-items: center;
		gap: var(--space-3);
		min-width: 0;
	}
</style>
