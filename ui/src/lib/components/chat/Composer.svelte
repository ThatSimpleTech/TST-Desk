<script lang="ts">
	import { composerKey, scrollBy } from "../../transcript-keys";
	// Message composer (TD-1004, restyled TD-1604): a lifted card — ≈24px
	// radius, hairline border, whisper shadow — holding the textarea and one
	// circular accent button that morphs send → stop while a turn runs
	// (Esc cancels too, TD-1609). Enter submits, Shift+Enter newlines,
	// auto-grows to eight rows before scrolling internally.
	//
	// The draft fills the card. Under it, a toolbar keeps Plan and the model
	// dropdowns on the left and Send on the right — the same split Cursor
	// uses, so the message is never squeezed beside the controls.
	//
	// A PDF, DOCX or XLSX attaches too and is sent as its text (TD-5131):
	// staging one asks the daemon to extract it, and its chip shows the
	// pages or sheets and a token count when the answer comes back.
	//
	// Text files and PNG/JPEG/GIF/WebP images attach here three ways
	// (TD-1709): the paperclip's picker, drag-and-drop onto the card, and
	// paste. The refusal shown inline is a courtesy — the daemon refuses
	// the same file again on arrival, and that is the gate that actually
	// holds. Deliberately no `accept` filter on the picker: a file the
	// user cannot even select produces no copy explaining why, and the
	// copy is the point.
	import { onMount, untrack } from "svelte";
	import {
		acceptAttachment,
		applyExtracted,
		extractRequest,
		unmeasurePending,
		toChips,
		type AttachmentDraft,
		type AttachmentRefusal,
	} from "../../attachments";
	import { shouldSubmit, type RefusedSend } from "../../chat-store";
	import { composing } from "../../ime";
	import { capturePhoto, captureRoute, photoName } from "../../camera";
	import { detectPlatform } from "../../sent-files";
	import { COMPOSER_LINE_PADDING, keyboardInsetPx } from "../../composer-layout";
	import { commands, loadCommands } from "../../commands.svelte.js";
	import { appendWords } from "../../draft-store";
	import { dictation } from "../../dictation.svelte.js";
	import { acceptPickDrafts } from "../../design";
	import { clearPicks, design, removePick } from "../../design.svelte.js";
	import { LatePress } from "../../fresh-press";
	import type { AttachmentLimits, VisionSource } from "../../protocol";
	import { grok, matchingGrokCommands, runGrokCommand } from "../../grok.svelte.js";
	import { addWordsTo, isNewChatBox, NEW_CHAT, newChatOpens, sendOnceOpen } from "../../new-chat-box.svelte.js";
	import { pastedText } from "../../paste";
	import { localWorkspacePath, session } from "../../session-status.svelte.js";
	import { onConnectionState, onDaemonEvent, sendToDaemon } from "../../connection-status.svelte.js";
	import {
		BUILTIN_SLASH_ITEMS,
		filterCommands,
		insertCommandBody,
		mergeSlashItems,
		slashQuery,
		type SlashItem,
	} from "../../slash-commands";
	import { stack } from "../../stack-store.svelte.js";
	import { look } from "../../looks/store.svelte.js";
	import Icon from "../Icon.svelte";
	import AttachmentChips from "./AttachmentChips.svelte";
	import DesignChips from "./DesignChips.svelte";
	import DictationButton from "./DictationButton.svelte";
	import ModelControls from "./ModelControls.svelte";
	import SlashPalette from "./SlashPalette.svelte";
	import WorkFreelyNote from "./WorkFreelyNote.svelte";

	let {
		disabled = false,
		held = null,
		running = false,
		value = $bindable(""),
		limits,
		allowImages = false,
		imagesSource = 'none',
		commandsWait = false,
		onsubmit,
		oncancel,
		returned = $bindable(null),
	}: {
		disabled?: boolean;
		/** Why a message can't be sent right now, or null (old:UI-07). It can
		    still be written; only what needs the engine is held. */
		held?: string | null;
		/** A turn is in flight; the send button becomes stop. */
		running?: boolean;
		/** Draft text — bindable so the greeting's suggestion chips can insert
		    text (TD-1605) without owning the textarea. */
		value?: string;
		/** The workspace's caps, from `boundary_update` (TD-1709). */
		limits: AttachmentLimits;
		/** Active tier accepts images (TD-4705), from `tier_state`. */
		allowImages?: boolean;
		/** What decided `allowImages` (TD-5435), from `tier_state.vision_source`. */
		imagesSource?: VisionSource;
		/** The chat has not said yet which engine it runs on, so what a "/"
		    means here is not known (TD-5553). */
		commandsWait?: boolean;
		onsubmit: (text: string, attachments: readonly AttachmentDraft[]) => void;
		oncancel?: () => void;
		/** COMPOSER-04: a refused send's files and reason, given back by the
		    chat store. Taken once, then set back to null. */
		returned?: RefusedSend | null;
	} = $props();

	const MAX_ROWS = 8;

	let composerElement: HTMLDivElement | null = $state(null);
	let textarea: HTMLTextAreaElement | null = $state(null);
	let picker: HTMLInputElement | null = $state(null);
	let capturePicker: HTMLInputElement | null = $state(null);
	let attachments: AttachmentDraft[] = $state([]);
	let refusal: AttachmentRefusal | null = $state(null);
	let dragging = $state(false);
	let nextAttachmentId = 0;
	let slashIndex = $state(0);
	let slashDismissed = $state(false);

	// The keyboard: the visual viewport shrinks while it is up, and the
	// composer lifts by the difference. The CSS env() fallback covers the
	// shells that report keyboard-inset-height instead; the script covers
	// Android WebView, which reports neither. One listener, cleaned up.
	onMount(() => {
		const viewport = window.visualViewport;
		if (viewport == null) return;
		const sync = (): void => {
			const inset = keyboardInsetPx(viewPortHeight(), viewport.height, viewport.scale);
			composerElement?.style.setProperty("--kb-inset", `${inset}px`);
		};
		viewport.addEventListener("resize", sync);
		sync();
		return () => viewport.removeEventListener("resize", sync);
	});

	/** The layout viewport's height, which a WebView reports on innerHeight. */
	function viewPortHeight(): number {
		return window.innerHeight;
	}

	const query = $derived(slashQuery(value));
	const paletteOpen = $derived(query !== null && !slashDismissed);
	// Workspace commands are read from this computer's disk: they belong to
	// the session only when its workspace is local (TD-5015). Built-ins
	// (TD-5109) belong to the native loop; Grok has its own.
	const workspaceCommands = $derived(
		localWorkspacePath() !== null && commands.workspacePath === localWorkspacePath() ? commands.items : [],
	);
	const slashItems = $derived(
		mergeSlashItems(
			workspaceCommands,
			stack.skills,
			session.engine === "grok" ? [] : BUILTIN_SLASH_ITEMS,
		),
	);
	const visibleCommands = $derived(query === null ? [] : filterCommands(slashItems, query));

	$effect(() => {
		void visibleCommands.length;
		slashIndex = 0;
	});

	let lastQuery: string | null = null;
	$effect(() => {
		if (query !== lastQuery) {
			lastQuery = query;
			slashDismissed = false;
		}
	});

	/** The chat whose text went over one line. A look may then give the text a
	    row of its own; it keeps it until the box is empty, so nothing jumps
	    while a person writes (TD-5567). */
	let tallIn: string | null = $state(null);
	const tall = $derived(tallIn === (session.sessionId ?? ""));

	/** Counts how often the box came into view again. On a phone the list and the
	    Settings opened from it hide the chat, and a box that is not on the page
	    has no height to measure. */
	let shown = $state(0);
	$effect(() => {
		const box = textarea;
		if (box === null || typeof ResizeObserver === "undefined") return;
		let width = box.offsetWidth;
		const watch = new ResizeObserver(() => {
			if (width === 0 && box.offsetWidth > 0) shown += 1;
			width = box.offsetWidth;
		});
		watch.observe(box);
		return () => watch.disconnect();
	});

	// Re-measure on every edit; cap growth at MAX_ROWS lines. A look has its own
	// letters, so the same text can take another height in it (TD-5567).
	$effect(() => {
		void value;
		void tall;
		void look.current;
		void shown;
		const box = textarea;
		if (box === null) return;
		const computed = parseFloat(getComputedStyle(box).lineHeight);
		const lineHeight = Number.isFinite(computed) ? computed : 24;
		const maxHeight = lineHeight * MAX_ROWS + COMPOSER_LINE_PADDING;
		box.style.height = "auto";
		const needed = box.scrollHeight;
		if (needed > 0) box.style.height = `${Math.min(needed, maxHeight)}px`;
		if (value === "") tallIn = null;
		else if (needed > lineHeight * 2) tallIn = session.sessionId ?? "";
	});

	/** Vet each file against the caps and the text test, one at a time so the
	    running total counts what earlier files in the same drop already took.
	    The first refusal stops the batch and is what the user is told: naming
	    one file and its fix beats a list nobody reads. */
	async function addFiles(files: readonly File[]): Promise<void> {
		pastedPicture = null;
		await forThisBox(async (box) => {
			const read: { name: string; bytes: Uint8Array }[] = [];
			for (const file of files) {
				const bytes = await file.arrayBuffer().catch(() => null);
				// Gone, or not ours to read. Without a word the message went without it.
				if (bytes === null) return refuse(box, { name: file.name, code: "attachment_unreadable", message: `${file.name} could not be read.` });
				read.push({ name: file.name, bytes: new Uint8Array(bytes) });
			}
			addBytes(read, box);
		});
	}

	/** The same gate as addFiles, for bytes that never were a File — a camera
	    frame arrives as bytes already (a File is just bytes with a name). */
	function addBytes(files: readonly { name: string; bytes: Uint8Array }[], box: StagingBox): void {
		const here = box.id === stagedFor;
		if (disabled && here) return;
		const caps = here ? { limits, allowImages, imagesSource } : box.caps;
		let staged: AttachmentDraft[] = here ? attachments : (stagedByChat.get(box.id)?.files ?? []);
		let refused: AttachmentRefusal | null = null;
		for (const file of files) {
			const outcome = acceptAttachment(file.name, file.bytes, caps.limits, staged, caps.allowImages, caps.imagesSource);
			if (!outcome.ok) {
				refused = outcome.refusal;
				break;
			}
			nextAttachmentId += 1;
			const draft: AttachmentDraft = { ...outcome.draft, id: `a${nextAttachmentId}` };
			if (draft.document !== undefined) {
				const sessionId = here ? session.sessionId : null;
				// No session or no connection: the send measures it instead. So it
				// does for a chat that is not in view, where nobody takes the answer.
				const asked = sessionId !== null && sendToDaemon(extractRequest(sessionId, draft));
				if (!asked) draft.measure = { state: "unmeasured" };
			}
			staged = [...staged, draft];
		}
		if (here) {
			attachments = staged;
			refusal = refused;
			if (refused !== null) onTheWay = null;
		} else stagedByChat.set(box.id, { files: staged, refusal: refused, offer: stagedByChat.get(box.id)?.offer ?? null });
	}

	/** No file from *box*'s pick: said there, and a message that waits for it stays. */
	function refuse(box: StagingBox, refused: AttachmentRefusal): void {
		if (box.id === stagedFor) {
			refusal = refused;
			onTheWay = null;
		} else stagedByChat.set(box.id, { files: [], offer: null, ...stagedByChat.get(box.id), refusal: refused });
	}

	// The daemon's answer for a staged document (TD-5131), matched by the
	// draft's id. A refusal drops that chip and says why.
	$effect(() =>
		onDaemonEvent((event) => {
			if (event.type !== "attachment_extracted") return;
			const result = applyExtracted(attachments, event, limits);
			attachments = result.drafts;
			if (result.refusal !== null) refusal = result.refusal;
		}),
	);

	// COMPOSER-04: the daemon refused a send. Its files come back ahead of
	// anything staged since, and the reason stays under the composer.
	$effect(() => {
		const back = returned;
		if (back === null) return;
		untrack(() => {
			const files = back.files.map((file) => ({ ...file, id: `a${++nextAttachmentId}` }));
			attachments = [...files, ...attachments];
			if (back.message !== "") {
				refusal = { name: files[0]?.name ?? "", code: back.code, message: back.message };
			}
			returned = null;
		});
	});

	// COMPOSER-02: staged files belong to the chat they were staged in. The
	// composer stays mounted when the chat changes, so they are parked under
	// that chat and the new chat's own come back; a file meant for a local
	// model is never sent to the next chat, which may be a hosted one.
	// While a new chat opens the box is that chat's (TD-5527): what is staged
	// then goes where its words go, to the new chat or back to the box in view.
	// So does the picture beside a pasted text that is only offered (TD-5605).
	interface Staged {
		files: AttachmentDraft[];
		refusal: AttachmentRefusal | null;
		offer: File[] | null;
	}
	const stagedByChat = new Map<string | null, Staged>();
	let stagedFor: string | null = $state(untrack(() => session.sessionId));

	/** The box a file was picked in, a photo taken in or words spoken in, held
	    until they are there (TD-5552): another chat may be in view by then. */
	interface StagingBox {
		id: string | null;
		/** What its chat takes, for when it is no longer in view. */
		caps: { limits: AttachmentLimits; allowImages: boolean; imagesSource: VisionSource };
	}
	const awaited = new Set<StagingBox>();
	/** Those of them that wait for a file or a photo. */
	let reading: StagingBox[] = $state.raw([]);
	function thisBox(): StagingBox {
		return { id: stagedFor, caps: { limits, allowImages, imagesSource } };
	}
	async function forThisBox(work: (box: StagingBox) => Promise<void>): Promise<void> {
		const box = thisBox();
		awaited.add(box);
		reading = [...reading, box];
		try {
			await work(box);
		} finally {
			awaited.delete(box);
			reading = reading.filter((one) => one !== box);
		}
	}
	function unpark(id: string | null): Staged {
		const back = stagedByChat.get(id);
		stagedByChat.delete(id);
		// An answer to a read sent from the other chat may have been missed.
		const files = back?.files ?? [];
		return { files: unmeasurePending(files) ?? files, refusal: back?.refusal ?? null, offer: back?.offer ?? null };
	}
	$effect(() => {
		const id = isNewChatBox() ? NEW_CHAT : session.sessionId;
		const opens = newChatOpens();
		untrack(() => {
			if (id !== stagedFor) {
				if (attachments.length > 0 || refusal !== null || pastedPicture !== null) {
					stagedByChat.set(stagedFor, { files: attachments, refusal, offer: pastedPicture });
				}
				({ files: attachments, refusal, offer: pastedPicture } = unpark(id));
				// Sent into a chat that was still opening: it goes on in that chat, and
				// not in the one before it when none came.
				const came = stagedFor === NEW_CHAT && !opens && session.sessionId !== onTheWay?.over;
				if (onTheWay !== null) onTheWay = came ? { ...onTheWay, box: id } : null;
				stagedFor = id;
			}
			if (opens) return;
			// The new chat's box is this one now, or it gave everything to it.
			for (const box of awaited) if (box.id === NEW_CHAT) box.id = id;
			reading = [...reading];
			if (!stagedByChat.has(NEW_CHAT)) return;
			const late = unpark(NEW_CHAT);
			attachments = [...attachments, ...late.files];
			refusal = late.refusal ?? refusal;
			pastedPicture = late.offer ?? pastedPicture;
		});
	});

	// TD-5161: a dropped connection never answers; don't leave "reading…".
	$effect(() =>
		onConnectionState((state) => {
			if (state === "connected") return;
			const fallen = unmeasurePending(attachments);
			if (fallen !== null) attachments = fallen;
		}),
	);

	function removeAttachment(index: number): void {
		attachments = attachments.filter((_, i) => i !== index);
		refusal = null;
	}

	function handlePick(event: Event): void {
		const input = event.currentTarget as HTMLInputElement;
		void addFiles([...(input.files ?? [])]);
		// Reset so picking the same file twice in a row still fires a change.
		input.value = "";
		attachMenuOpen = false;
	}

	// The paperclip opens a two-item menu: pick a file, or take a photo. The
	// photo path opens the camera, grabs one frame as PNG, and hands the bytes
	// to the same attachment gate as a picked file — the caps do not care where
	// the bytes came from, and a refusal here is the same courtesy copy.
	let attachMenuOpen = $state(false);
	let cameraBusy = $state(false);

	// Close the menu when focus or a click lands outside it. The rail's menus
	// close on toggle alone; this one is anchored over the toolbar, so a click
	// elsewhere needs to dismiss it too.
	$effect(() => {
		if (!attachMenuOpen) return;
		const onPointerDown = (event: PointerEvent): void => {
			if (!event.composedPath().some((el) => el instanceof HTMLElement && el.classList.contains("attach-wrap"))) {
				attachMenuOpen = false;
			}
		};
		const onKey = (event: KeyboardEvent): void => {
			if (event.key !== "Escape" || !attachMenuOpen) return;
			// The menu is the layer: the key stops here, not at the turn (TD-5406).
			event.preventDefault();
			attachMenuOpen = false;
		};
		document.addEventListener("pointerdown", onPointerDown);
		document.addEventListener("keydown", onKey);
		return () => {
			document.removeEventListener("pointerdown", onPointerDown);
			document.removeEventListener("keydown", onKey);
		};
	});

	async function takePhoto(): Promise<void> {
		attachMenuOpen = false;
		if (cameraBusy) return;
		// On Android the camera *app* opens and the shot comes back through the
		// file-input path; getUserMedia there would capture silently without
		// ever opening the camera UI. Everywhere else (desktop) capture in-page.
		if (captureRoute(detectPlatform()) === "camera-app") {
			capturePicker?.click();
			return;
		}
		cameraBusy = true;
		try {
			await forThisBox(async (box) => {
				const outcome = await capturePhoto();
				if (outcome.ok) addBytes([{ name: photoName(), bytes: outcome.bytes }], box);
				else if (box.id === stagedFor) {
					refusal = { name: photoName(), code: outcome.failure.code, message: outcome.failure.message };
				}
			});
		} finally {
			cameraBusy = false;
		}
	}

	function handleDrop(event: DragEvent): void {
		dragging = false;
		const files = [...(event.dataTransfer?.files ?? [])];
		if (files.length === 0) return;
		event.preventDefault();
		void addFiles(files);
	}

	function handlePaste(event: ClipboardEvent): void {
		const files = [...(event.clipboardData?.files ?? [])];
		pastedPicture = null;
		// No files on the clipboard means an ordinary text paste; leave it be.
		if (files.length === 0) return;
		// Cells of a sheet come as text and as a picture of themselves: the
		// text is pasted, as anywhere, and the picture is offered.
		if (pastedText(event.clipboardData?.getData("text/plain") ?? "", files) !== null) {
			if (allowImages) pastedPicture = files;
			return;
		}
		event.preventDefault();
		void addFiles(files);
	}

	// A running turn no longer refuses the submit (TD-1704): the store parks
	// the text as a queued row instead. The button still morphs to stop, so
	// while a turn runs Enter is the way in — the queued row above the card
	// is the confirmation that it landed.
	function submit(): void {
		const text = value.trim();
		const picks = acceptPickDrafts(design.picks, limits, attachments);
		if (!picks.ok) {
			refusal = { name: "design-pick.json", code: "attachment_too_many", message: picks.message };
			return;
		}
		const outgoing: AttachmentDraft[] = [
			...attachments,
			...picks.drafts.map((d, i) => ({ ...d, id: `d${i}` })),
		];
		// TD-1709: attached files alone are a message worth sending.
		if ((text === "" && outgoing.length === 0 && !fileOnTheWay) || disabled || held !== null) return;
		if (fileOnTheWay || (commandsWait && text.startsWith("/"))) {
			onTheWay = { text, box: stagedFor, over: session.sessionId };
			return;
		}
		pastedPicture = null;
		dictation.error = null;
		onsubmit(text, outgoing);
		value = "";
		attachments = [];
		clearPicks();
		refusal = null;
	}

	/** One place has Send and, while a turn runs, Stop: a press for the one is no
	 *  press for the other (TD-5611). What is typed, pasted or attached changes
	 *  neither of them. */
	const stops = $derived(running && !disabled && held === null);
	const press = new LatePress(() => [stops, session.sessionId, stops ? "" : value]);
	let was = untrack(() => stops);
	$effect.pre(() => {
		if (stops !== was) press.changed();
		was = stops;
	});

	/** A file or a photo for the box in view is still being read. */
	const fileOnTheWay = $derived(reading.some((box) => box.id === stagedFor));

	/** A command given before its chat said which engine reads it, or a message
	    whose file is still being read: it went without the file, which then lay
	    in the empty box (TD-5605). It stays in the box with its files and goes
	    out by itself, unless it is changed, its file is refused or the chat is
	    left meanwhile. `over` is the chat in view when it was sent. */
	let onTheWay: { text: string; box: string | null; over: string | null } | null = $state.raw(null);
	$effect(() => {
		if (onTheWay === null) return;
		if (value.trim() !== onTheWay.text || (isNewChatBox() ? NEW_CHAT : session.sessionId) !== onTheWay.box) onTheWay = null;
		else if (!fileOnTheWay && !(commandsWait && onTheWay.text.startsWith("/"))) {
			onTheWay = null;
			untrack(submit);
		}
	});

	/** The picture beside a text that was just pasted. */
	let pastedPicture: File[] | null = $state(null);

	let slashHits = $derived(value.startsWith("/") ? matchingGrokCommands(value, session.sessionId) : []);

	function pickSlash(name: string): void {
		if (session.sessionId === null) {
			value = `/${name} `;
			return;
		}
		const rest = value.replace(/^\/\S*\s*/, "");
		// The list is the chat's before it: the new one runs the command if it
		// is Grok's too, and else has the words in its box (TD-5547).
		if (isNewChatBox()) {
			const run = (): boolean =>
				session.engine === "grok" && session.sessionId !== null && runGrokCommand(session.sessionId, name, rest);
			sendOnceOpen({ text: `/${name} ${rest}`, files: [], send: run });
			value = "";
			return;
		}
		// The draft stays when nothing was sent.
		if (!runGrokCommand(session.sessionId, name, rest)) return;
		value = "";
		attachments = [];
		refusal = null;
	}

	function applyCommand(command: SlashItem, send: boolean): void {
		if (command.too_large) return;
		value = insertCommandBody(value, command.body);
		if (send) submit();
	}

	function handleFocus(): void {
		const path = localWorkspacePath();
		if (path !== null) loadCommands(path);
	}

	// WebKit ends a composition before it delivers the Enter that accepted
	// it, so the flag drops one task after compositionend (COMPOSER-08).
	let imeActive = false;

	function compositionEnded(): void {
		setTimeout(() => (imeActive = false), 0);
	}

	function handleKeydown(event: KeyboardEvent): void {
		if (composing(event, imeActive)) return;
		// Page Up and Page Down read the conversation from here (TD-5410).
		const scroll = textarea ? composerKey(event, textarea) : null;
		if (scroll !== null && scrollBy(scroll)) {
			event.preventDefault();
			return;
		}
		if (slashHits.length > 0 && event.key === "Tab") {
			event.preventDefault();
			pickSlash(slashHits[0].name);
			return;
		}
		if (paletteOpen) {
			if (event.key === "ArrowDown") {
				event.preventDefault();
				if (visibleCommands.length === 0) return;
				slashIndex = (slashIndex + 1) % visibleCommands.length;
				return;
			}
			if (event.key === "ArrowUp") {
				event.preventDefault();
				if (visibleCommands.length === 0) return;
				slashIndex = (slashIndex - 1 + visibleCommands.length) % visibleCommands.length;
				return;
			}
			if (event.key === "Escape") {
				event.preventDefault();
				slashDismissed = true;
				return;
			}
			if (event.key === "Enter" && !event.shiftKey) {
				event.preventDefault();
				const chosen = visibleCommands[slashIndex];
				if (chosen === undefined) return;
				applyCommand(chosen, event.metaKey || event.ctrlKey);
				return;
			}
		}
		if (shouldSubmit(event.key, event.shiftKey)) {
			event.preventDefault();
			submit();
		}
	}

	// Dictated words come back seconds later: they are for the box they were
	// spoken in (TD-5552).
	let spokenIn: StagingBox | null = null;
	$effect(() => {
		if (!dictation.holding) return;
		untrack(() => {
			if (spokenIn !== null) awaited.delete(spokenIn);
			spokenIn = thisBox();
			awaited.add(spokenIn);
		});
	});

	function appendDictation(text: string): void {
		const box = spokenIn;
		spokenIn = null;
		if (box !== null) awaited.delete(box);
		if (box === null || box.id === null || box.id === stagedFor) value = appendWords(value, text);
		else addWordsTo(box.id, text);
	}
</script>

<div class="composer" data-part="composer" bind:this={composerElement}>
	{#if slashHits.length > 0 && grok.commands.length > 0}
		<ul class="slash" data-part="composer-slash menu list" role="listbox" aria-label="Grok commands">
			{#each slashHits as cmd (cmd.name)}
				<li>
					<button data-part="composer-slash-item menu-item" type="button" onclick={() => pickSlash(cmd.name)}>
						<span class="slash-name" data-part="composer-slash-name">/{cmd.name}</span>
						<span class="slash-desc" data-part="composer-slash-desc">{cmd.description}</span>
					</button>
				</li>
			{/each}
		</ul>
	{/if}
	<!-- role/label so the drop target is announced, not just visible: the
	     textarea's own label says what to type, this one says what can be
	     dropped. -->
	<div
		class="card"
		data-part="composer-card card"
		role="group"
		aria-label="Message composer — drop text files here to attach them"
		class:dragging
		data-state={dragging ? 'dragging' : undefined}
		ondragover={(e) => {
			e.preventDefault();
			dragging = true;
		}}
		ondragleave={() => (dragging = false)}
		ondrop={handleDrop}
	>
		{#if design.picks.length > 0}
			<DesignChips picks={design.picks} onremove={removePick} />
		{/if}
		{#if attachments.length > 0}
			<AttachmentChips
				chips={toChips(attachments)}
				label="Attached files"
				onremove={removeAttachment}
			/>
		{/if}
		{#if paletteOpen}
			<SlashPalette
				items={visibleCommands}
				selectedIndex={slashIndex}
				oninsert={(command) => applyCommand(command, false)}
				onsend={(command) => applyCommand(command, true)}
				onhover={(index) => (slashIndex = index)}
			/>
		{/if}
		<div class="entry" data-part="composer-entry" data-state={tall ? "tall" : undefined} data-model-placement="footer">
			<div class="draft" data-part="composer-draft">
				<textarea
					data-part="field-bare"
					bind:this={textarea}
					data-undo-scope={session.sessionId ?? ""}
					bind:value
					rows="1"
					{disabled}
					placeholder={disabled ? "Waiting for a session…" : "Message the agent…"}
					aria-label="Message composer"
					aria-controls={paletteOpen ? "slash-list" : undefined}
					aria-autocomplete="list"
					onkeydown={handleKeydown}
					oncompositionstart={() => (imeActive = true)}
					oncompositionend={compositionEnded}
					onpaste={handlePaste}
					onfocus={handleFocus}
				></textarea>
			</div>
			<div class="bar" data-part="composer-bar">
				<div class="model-slot" data-part="composer-model-slot">
					<ModelControls />
				</div>
				<div class="actions" data-part="composer-actions actions">
					<DictationButton disabled={disabled || held !== null} ontranscript={appendDictation} />
					<div class="attach-wrap" data-part="composer-attach-slot">
						<input
							bind:this={picker}
							type="file"
							multiple
							class="picker"
							data-part="composer-picker"
							tabindex="-1"
							aria-hidden="true"
							onchange={handlePick}
						/>
						<!-- Camera-app route (Android): `capture` makes the shell launch the
						     camera instead of the picker; the shot returns on the same
						     change path. Ignored on desktop, where this input is never used. -->
						<input
							bind:this={capturePicker}
							type="file"
							accept="image/png,image/jpeg"
							capture="environment"
							class="picker"
							data-part="composer-picker"
							tabindex="-1"
							aria-hidden="true"
							onchange={handlePick}
						/>
						<button
							type="button"
							class="attach"
							data-part="composer-attach icon-button"
							{disabled}
							title="Attach a file or take a photo"
							aria-label="Attach a file or take a photo"
							aria-haspopup="menu"
							aria-expanded={attachMenuOpen}
							onclick={() => (attachMenuOpen = !attachMenuOpen)}
						>
							<Icon name="paperclip" size={16} />
						</button>
						{#if attachMenuOpen}
							<div class="attach-menu" data-part="composer-attach-menu menu" role="menu" aria-label="Add attachment">
								<button
									type="button"
									class="attach-item"
									data-part="composer-attach-item menu-item"
									role="menuitem"
									onclick={() => {
										attachMenuOpen = false;
										picker?.click();
									}}
								>
									<Icon name="file" size={14} />
									<span>Upload files</span>
								</button>
								<button
									type="button"
									class="attach-item"
									data-part="composer-attach-item menu-item"
									role="menuitem"
									disabled={cameraBusy}
									onclick={() => void takePhoto()}
								>
									<Icon name="camera" size={14} />
									<span>{cameraBusy ? "Taking a photo…" : "Take a photo"}</span>
								</button>
							</div>
						{/if}
					</div>
					{#if stops}
						<button
							{@attach press.watch}
							type="button"
							class="send"
							data-part="composer-send icon-button button-primary"
							title="Stop this turn (Esc in the message box)"
							onclick={() => oncancel?.()}
							aria-label="Stop this turn"
						>
							<Icon name="stop" size={14} filled />
						</button>
					{:else}
						<button
							{@attach press.watch}
							type="button"
							class="send"
							data-part="composer-send icon-button button-primary"
							disabled={disabled || held !== null}
							title={held ?? "Send message"}
							onclick={submit}
							aria-label="Send message"
						>
							<Icon name="arrow-up" size={18} />
						</button>
					{/if}
				</div>
			</div>
		</div>
	</div>
	{#if onTheWay !== null && fileOnTheWay}
		<p class="offer" data-part="composer-offer" role="status">The message goes out as soon as its file is read.</p>
	{/if}
	<WorkFreelyNote />
	{#if pastedPicture !== null}
		<p class="offer" data-part="composer-offer">
			<button type="button" data-part="composer-offer-attach link-button" onclick={() => void addFiles(pastedPicture ?? [])}>
				Attach it as a picture too
			</button>
		</p>
	{/if}
	{#if refusal !== null}
		<p class="refusal" data-part="composer-refusal error" role="alert">{refusal.message}</p>
	{/if}
	{#if dictation.error !== null}
		<!-- The button's own words are a tooltip, which nobody sees who does not
		     look for one. -->
		<p class="refusal" data-part="composer-refusal error" role="status">{dictation.error}</p>
	{/if}
</div>

<style>
	.composer {
		/* The keyboard lifts the card and its toolbar by its own height:
		   shells that report an IME inset supply it through env(), and the
		   mounted script writes Android WebView's measured difference into
		   the same property inline. Zero when the keyboard is down. */
		--kb-inset: env(keyboard-inset-height, 0px);
		padding:
			var(--space-2) var(--space-4)
			calc(var(--kb-inset) + var(--space-3));
	}

	.slash {
		list-style: none;
		margin: 0 0 var(--space-2);
		padding: 0;
		border: 1px solid var(--color-hairline);
		border-radius: var(--radius-md);
		background: var(--color-lifted);
		box-shadow: var(--shadow-md);
		animation: rise var(--dur-enter) var(--ease-out);
		max-height: 12rem;
		overflow-y: auto;
	}
	.slash button {
		display: flex;
		gap: var(--space-2);
		width: 100%;
		text-align: left;
		background: none;
		border: 0;
		color: inherit;
		padding: 6px 10px;
		cursor: pointer;
		font-size: var(--text-sm);
	}
	.slash-name {
		font-family: var(--font-mono);
	}
	.slash-desc {
		color: var(--color-ink-muted);
	}

	/* The card carries the chrome; the textarea inside is chromeless. */
	.card {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		padding: var(--space-3) var(--space-3) var(--space-2);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--composer-radius);
		box-shadow: var(--composer-shadow);
		transition:
			border-color var(--transition-fast),
			background var(--transition-fast);
	}

	.card:focus-within {
		border-color: var(--color-field-focus);
	}

	/* A file is over the card: say so before it lands. */
	.card.dragging {
		border-color: var(--color-field-focus);
		background: var(--color-sunken);
	}

	.entry {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
		min-width: 0;
	}

	.draft {
		min-width: 0;
	}

	/* Text above, choices on the left, send on the right. The attach menu
	   positions against this card on narrow screens. */
	.bar {
		position: relative;
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-2);
		min-width: 0;
	}

	.model-slot {
		display: flex;
		align-items: center;
		min-width: 0;
		flex: 1;
	}

	.model-slot:empty {
		display: none;
	}

	.actions {
		display: flex;
		align-items: center;
		gap: var(--space-1);
		flex-shrink: 0;
		margin-left: auto;
	}

	textarea {
		width: 100%;
		resize: none;
		padding: var(--space-2) 0;
		font-family: var(--font-sans);
		font-size: var(--text-base);
		line-height: var(--leading-normal);
		color: var(--color-ink);
		background: transparent;
		border: none;
		outline: none;
	}

	textarea:disabled {
		opacity: 0.6;
		cursor: not-allowed;
	}

	/* The native control is never shown; the paperclip drives it. */
	.picker {
		display: none;
	}

	.attach-wrap {
		position: relative;
		display: inline-flex;
	}

	/* The two-item add menu: upload, or take a photo. Anchored above the
	   toolbar because the composer sits at the bottom edge of the window
	   (or of the keyboard's top, once --kb-inset lifts it there),
	   and anchored to the right so it opens leftward — the paperclip sits
	   at the right edge of the toolbar, and a left-anchored menu hangs off
	   the screen on narrow viewports. */
	.attach-menu {
		position: absolute;
		bottom: calc(100% + var(--space-1));
		right: 0;
		z-index: 10;
		display: flex;
		flex-direction: column;
		min-width: 160px;
		padding: var(--space-1);
		background: var(--color-lifted);
		border: var(--border-width) solid var(--color-hairline);
		border-radius: var(--radius-md);
	}

	/* Narrow viewport (TD-3701 breakpoint): overlay to the centre of the
	   composer instead of hanging off the screen edge. Dropping the wrap's
	   anchor lets the menu position against the bar, which spans the card. */
	@media (max-width: 639px), (pointer: coarse) and (max-device-height: 499px) {
		.attach-wrap {
			position: static;
		}
		.attach-menu {
			right: auto;
			left: 50%;
			transform: translateX(-50%);
		}
	}

	.attach-item {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		padding: var(--space-1) var(--space-2);
		font-size: var(--text-sm);
		text-align: left;
		color: var(--color-ink);
		background: transparent;
		border: none;
		border-radius: var(--radius-sm);
		cursor: pointer;
	}

	.attach-item:hover:not(:disabled) {
		background: var(--color-sunken);
	}

	.attach-item:focus-visible {
		outline: var(--focus-ring);
		outline-offset: -1px;
	}

	.attach-item:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}

	.attach {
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

	.attach:hover:not(:disabled) {
		color: var(--color-ink);
		background: var(--color-sunken);
	}

	.attach:focus-visible {
		outline: var(--focus-ring);
		outline-offset: 1px;
	}

	.attach:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}

	.send {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		flex-shrink: 0;
		width: var(--space-8);
		height: var(--space-8);
		color: var(--color-on-primary);
		background: var(--color-primary);
		border: none;
		border-radius: var(--radius-round);
		cursor: pointer;
		transition: background var(--transition-fast);
	}

	.send:hover:not(:disabled) {
		background: var(--color-primary-hover);
	}

	.send:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}

	.offer {
		margin: 0;
		padding-top: var(--space-2);
		font-size: var(--text-xs);
		text-align: center;
	}

	.offer button {
		padding: 0;
		font-size: var(--text-xs);
		color: var(--color-link);
		background: transparent;
		border: 0;
		text-decoration: underline;
		cursor: pointer;
	}

	.refusal {
		margin: 0;
		padding-top: var(--space-2);
		font-size: var(--text-xs);
		text-align: center;
		color: var(--color-warn);
	}

	/* A phone on its side has room for the text and its buttons on one line,
	   and the chat needs the other one. */
	@media (pointer: coarse) and (max-device-height: 499px) {
		.composer {
			padding-top: 0;
			padding-bottom: calc(var(--kb-inset) + var(--space-2));
		}

		.card {
			padding: var(--space-1) var(--space-2) var(--space-1) var(--space-3);
		}

		.entry {
			flex-direction: row;
			align-items: flex-end;
			gap: var(--space-2);
		}

		.draft {
			flex: 1;
		}

		.bar {
			flex: none;
		}
	}
</style>
