<script lang="ts">
	// Whether the chat on screen asks before it acts (TD-5586), a chip beside the
	// model's with a menu like its own: the shared hooks (`model-chip`,
	// `model-menu`) give it the same look in every design. While approvals are
	// off for all chats it says that, and leads to the switch that decides.
	import { FREE_FOR_ALL, permissionLabel, PERMISSION_CHOICES, whyNotAtEnd } from "../../chat-permissions";
	import { choosePermissions, freeClosed } from "../../chat-permissions.svelte.js";
	import { machineNameFor } from "../../machines.svelte.js";
	import type { ChatPermissions } from "../../protocol";
	import { session } from "../../session-status.svelte.js";
	import { openSettings, settings } from "../../settings.svelte.js";

	let open = $state(false);
	let chip: HTMLButtonElement | null = $state(null);

	// Another computer's chat is set there: no computer may let another's chat
	// work freely. Shown only when it said that it does, which is all we know.
	const elsewhere = $derived(machineNameFor(session.sessionId));
	const shown = $derived(elsewhere === null ? settings.chatPermissions : ["at_end", "free"].includes(session.permissions));
	const forAll = $derived(elsewhere === null && settings.skipAllApprovals);
	const label = $derived(forAll ? FREE_FOR_ALL : permissionLabel(session.permissions));
	const closed: Record<ChatPermissions, string> = $derived({
		ask: "",
		at_end: whyNotAtEnd(session.engine),
		free: freeClosed(),
	});

	// The menu belongs to the chat it was opened in.
	$effect(() => {
		void session.sessionId;
		open = false;
	});

	function choose(id: ChatPermissions): void {
		open = false;
		chip?.focus();
		if (id !== session.permissions) choosePermissions(id);
	}

	function toSwitch(): void {
		open = false;
		openSettings("policy");
	}

	$effect(() => {
		if (!open) return;
		const onPointerDown = (event: PointerEvent): void => {
			if (chip?.parentElement != null && !event.composedPath().includes(chip.parentElement)) open = false;
		};
		const onKey = (event: KeyboardEvent): void => {
			if (event.key !== "Escape") return;
			// The menu is the layer: the key stops here (TD-5406).
			event.preventDefault();
			open = false;
			chip?.focus();
		};
		document.addEventListener("pointerdown", onPointerDown);
		document.addEventListener("keydown", onKey);
		return () => {
			document.removeEventListener("pointerdown", onPointerDown);
			document.removeEventListener("keydown", onKey);
		};
	});
</script>

{#if shown}
	<span class="asks" data-part="permission-picker model-picker">
		<button
			class="chip"
			data-part="permission-chip model-chip chip"
			data-state={forAll || session.permissions === "free" ? "free" : undefined}
			type="button"
			bind:this={chip}
			disabled={elsewhere !== null}
			title={elsewhere === null ? undefined : `This chat is on ${elsewhere}. Change it there.`}
			aria-label={`Permissions: ${label}`}
			aria-haspopup="menu"
			aria-expanded={open}
			onclick={() => (open = !open)}
		>
			<span class="chip-label">{label}</span>
			<span class="caret" data-part="model-caret" aria-hidden="true"></span>
		</button>
		{#if open}
			<div class="menu" data-part="permission-menu model-menu menu" role="menu" aria-label="Permissions">
				{#if forAll}
					<p class="hint" data-part="model-hint hint">Every chat on this computer runs without asking.</p>
					<button class="item" data-part="permission-switch model-item menu-item" type="button" role="menuitem" onclick={toSwitch}>
						<span class="label" data-part="model-label">Change it in Settings</span>
					</button>
				{:else}
					{#each PERMISSION_CHOICES as choice (choice.id)}
						{@const picked = choice.id === session.permissions}
						{@const shut = !picked && closed[choice.id] !== ""}
						<button
							class="item"
							data-part="permission-item model-item menu-item"
							type="button"
							role="menuitemradio"
							aria-checked={picked}
							disabled={shut}
							onclick={() => choose(choice.id)}
						>
							<span class="text" data-part="model-text">
								<span class="label" data-part="model-label">{choice.label}</span>
								<span class="sub" data-part="model-sub">{shut ? closed[choice.id] : choice.sub}</span>
							</span>
							<span class="check" data-part="model-check" aria-hidden="true">{picked ? "✓" : ""}</span>
						</button>
					{/each}
				{/if}
			</div>
		{/if}
	</span>
{/if}

<style>
	.asks {
		position: relative;
		display: inline-flex;
		min-width: 0;
		max-width: 100%;
	}

	.chip {
		display: inline-flex;
		align-items: center;
		gap: var(--space-1);
		min-width: 0;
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

	.chip-label {
		display: block;
		min-width: 0;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.chip:hover:not(:disabled) {
		background: var(--color-sunken);
		color: var(--color-ink);
	}

	.chip:disabled {
		opacity: 0.45;
		cursor: not-allowed;
	}

	.caret {
		flex-shrink: 0;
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

	/* Narrow (the composer's own breakpoint): against the bar, which spans the
	   card, as the attach menu; from this chip it ran off the screen. */
	@media (max-width: 639px), (pointer: coarse) and (max-device-height: 499px) {
		.asks {
			position: static;
		}
	}

	.item {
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

	.item:hover:not(:disabled) {
		background: var(--color-sunken);
	}

	.item:focus-visible {
		outline: var(--focus-ring);
		outline-offset: -1px;
	}

	.item:disabled {
		color: var(--color-ink-muted);
		cursor: not-allowed;
	}

	.text {
		display: flex;
		flex: 1;
		flex-direction: column;
		min-width: 0;
	}

	.sub,
	.hint {
		font-size: var(--text-xs);
		color: var(--color-ink-secondary);
	}

	.hint {
		margin: 0;
		padding: var(--space-1) var(--space-2);
	}

	.check {
		width: 1em;
		color: var(--color-ink-secondary);
	}
</style>
