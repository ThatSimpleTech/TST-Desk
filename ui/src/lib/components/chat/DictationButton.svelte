<script lang="ts">
	// Hold-to-talk control (TD-4701). Hidden unless setup_state says
	// speech_enabled. The mic opens only while this is held, or between two
	// presses of Space or Enter: a screen reader sends a press and no more.
	// A key that is held ends it when it is let go, as a finger does. The
	// message box says what went wrong.
	import {
		beginHold,
		cancelHold,
		dictation,
		endHold,
		onTranscript,
		startDictation,
	} from "../../dictation.svelte.js";
	import { settings } from "../../settings.svelte.js";
	import Icon from "../Icon.svelte";

	let {
		disabled = false,
		ontranscript,
	}: {
		disabled?: boolean;
		ontranscript: (text: string) => void;
	} = $props();

	$effect(() => {
		const stop = startDictation();
		const off = onTranscript(ontranscript);
		return () => {
			off();
			stop();
		};
	});

	/** Started with a key or a screen reader's press, so the next one ends it. */
	let byKey = $state(false);
	/** That key is still down, long enough to repeat. */
	let keyHeld = false;
	/** A key asked for the microphone and it has not opened yet. */
	let opening = false;

	function label(): string {
		if (dictation.transcribing) return "Transcribing…";
		if (dictation.holding) return byKey ? "Press again to transcribe" : "Release to transcribe";
		if (dictation.error) return dictation.error;
		if (!settings.speechReady) {
			return "Set speech.base_url in config.yaml to a transcription endpoint. There is no cloud default.";
		}
		return "Hold to talk";
	}

	async function down(event: PointerEvent): Promise<void> {
		if (event.button !== 0 || disabled || dictation.transcribing) return;
		event.preventDefault();
		(event.currentTarget as HTMLButtonElement).setPointerCapture(event.pointerId);
		byKey = false;
		await beginHold();
	}

	async function toggle(): Promise<void> {
		if (disabled || dictation.transcribing) return;
		if (dictation.holding || opening) {
			await endHold();
			return;
		}
		byKey = opening = true;
		await beginHold();
		opening = false;
	}

	const presses = (event: KeyboardEvent): boolean => event.key === " " || event.key === "Enter";

	function keydown(event: KeyboardEvent): void {
		if (!presses(event)) return;
		// Without this the key would also click, and start a second time.
		event.preventDefault();
		if (event.repeat) keyHeld = byKey;
		else void toggle();
	}

	function keyup(event: KeyboardEvent): void {
		if (!presses(event)) return;
		event.preventDefault();
		if (keyHeld) void endHold();
		keyHeld = false;
	}

	/** A click no pointer made (its count is 0): a screen reader's. */
	function click(event: MouseEvent): void {
		if (event.detail === 0) void toggle();
	}
</script>

<!-- While it transcribes it takes no press, but stays a button that can have the
     focus: disabled, it lost it, and whoever works by key lost their place (TD-5605). -->
{#if settings.speechEnabled}
	<button
		type="button"
		class="mic"
		data-part="dictation-button icon-button"
		class:holding={dictation.holding}
		data-state={dictation.holding ? 'holding' : undefined}
		class:busy={dictation.transcribing}
		{disabled}
		aria-disabled={dictation.transcribing ? 'true' : undefined}
		title={label()}
		aria-label={label()}
		aria-pressed={dictation.holding}
		onpointerdown={down}
		onpointerup={() => void endHold()}
		onpointercancel={cancelHold}
		onkeydown={keydown}
		onkeyup={keyup}
		onclick={click}
	>
		<Icon name="mic" size={16} />
	</button>
{/if}

<style>
	.mic {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		flex-shrink: 0;
		width: var(--space-8);
		height: var(--space-8);
		color: var(--color-ink-muted);
		background: transparent;
		border: none;
		border-radius: var(--radius-round);
		cursor: pointer;
		transition:
			color var(--transition-fast),
			background var(--transition-fast);
	}

	/* The mouse is on it while it is held, too. */
	.mic:hover:not(:disabled, .holding, .busy) {
		color: var(--color-ink);
		background: var(--color-sunken);
	}

	.mic:focus-visible {
		outline: var(--focus-ring);
		outline-offset: 1px;
	}

	.mic:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}

	.mic.holding {
		color: var(--color-on-selected);
		background: var(--color-selected);
		opacity: 1;
		cursor: pointer;
	}

	.mic.busy {
		opacity: 0.5;
		cursor: wait;
	}
</style>
