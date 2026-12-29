// The speaker button under a reply (TD-5509).
//
// The voice lives on the computer running the daemon. This store cuts the
// reply into sentences, asks for them two ahead of the one being heard, and
// plays each the moment the one before it ends. A phone does the same over its
// own connection, so it has the same voice and downloads nothing.

import { chat } from "./chat-store.svelte.js";
import { onConnectionState, onEvent, sendToDaemon } from "./connection-status.svelte.js";
import type { DaemonEventUnion, ReadAloudAudio, ReadAloudInfo } from "./protocol";
import { speakable } from "./speakable";

const AHEAD = 2;
const WAV_HEADER = 44; // the daemon's WAV is always a plain one: header, then samples
const SAMPLE_RATE = 24_000;
/** How long the sound output may take to begin. Without one, WebKit on Linux
 *  leaves `resume()` open and says "interrupted" for good. */
export const OUTPUT_MS = 5_000;

export const readAloud = $state({
	/** null until the daemon has said; an older one never does. */
	voice: null as ReadAloudInfo | null,
	/** The reply being read, from the tap until its last word. */
	messageId: null as string | null,
	/** False while its first sentence is still being made. */
	speaking: false,
	/** The reply whose speaker was tapped with no voice here yet. */
	offeredFor: null as string | null,
	/** Why a reply is not being read. */
	problem: null as { messageId: string; text: string } | null,
});

interface Run {
	id: number;
	pieces: string[];
	asked: number;
	finished: number;
	/** When, on the audio clock, what is queued so far runs out. */
	until: number;
	playing: Set<AudioBufferSourceNode>;
}

let run: Run | null = null;
let runs = 0;
let wanted: { messageId: string; markdown: string } | null = null;
let audio: AudioContext | null = null;
let silence: ReturnType<typeof setTimeout> | undefined;

/** Start the sound output. Called from the tap: a phone allows it only then. */
function wake(): AudioContext {
	audio ??= new AudioContext();
	// Even when it says "running": a stop a moment ago may still be putting it to sleep.
	audio.resume().catch(() => fail("The sound output on this device would not start."));
	return audio;
}

/** The speaker button: read this reply, or stop if it is the one being read. */
export function toggleReadAloud(messageId: string, markdown: string): void {
	const again = readAloud.messageId === messageId;
	stopReadAloud();
	if (again) return;
	readAloud.problem = null;
	if (readAloud.voice?.status === "ready") {
		play(messageId, markdown);
		return;
	}
	if (readAloud.offeredFor === messageId) {
		dismissReadAloud();
		return;
	}
	wanted = { messageId, markdown };
	readAloud.offeredFor = messageId;
}

/** Yes to the download. The reply that was tapped is read when it is done. */
export function downloadVoice(): void {
	wake();
	sendToDaemon({ type: "install_read_aloud" });
}

/** Close the note under a reply. A download that has begun carries on. */
export function dismissReadAloud(): void {
	wanted = null;
	readAloud.offeredFor = null;
	readAloud.problem = null;
}

export function stopReadAloud(): void {
	if (run === null) return;
	const { playing } = run;
	run = null;
	clearTimeout(silence);
	for (const source of playing) {
		source.onended = null;
		source.stop();
	}
	readAloud.messageId = null;
	readAloud.speaking = false;
	sendToDaemon({ type: "stop_read_aloud" });
	void audio?.suspend();
}

function fail(text: string): void {
	const messageId = readAloud.messageId;
	stopReadAloud();
	if (messageId !== null) readAloud.problem = { messageId, text };
}

function play(messageId: string, markdown: string): void {
	const pieces = speakable(markdown);
	readAloud.messageId = messageId;
	readAloud.speaking = false;
	const output = wake();
	silence = setTimeout(() => {
		if (output.state === "running") return;
		fail("There is no sound output on this device, so the reply cannot be read aloud.");
		void output.close();
		audio = null; // the next tap looks for one again
	}, OUTPUT_MS);
	run = { id: ++runs, pieces, asked: 0, finished: 0, until: 0, playing: new Set() };
	if (pieces.length === 0) {
		fail("There is nothing to read in this reply: it is all code, tables or links.");
		return;
	}
	askAhead(run);
}

function askAhead(current: Run): void {
	while (current.asked < current.pieces.length && current.asked - current.finished <= AHEAD) {
		const id = `${current.id}-${current.asked}`;
		if (!sendToDaemon({ type: "read_aloud", id, text: current.pieces[current.asked] })) {
			fail("Not connected, so the reply cannot be read right now.");
			return;
		}
		current.asked++;
	}
}

function pieceDone(current: Run): void {
	if (run !== current) return;
	current.finished++;
	if (current.finished === current.pieces.length) stopReadAloud();
	else askAhead(current);
}

function samples(base64: string): Float32Array<ArrayBuffer> {
	const bytes = Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
	const pcm = new Int16Array(bytes.buffer, WAV_HEADER);
	return Float32Array.from(pcm, (sample) => sample / 32_768);
}

/** Sentences come back in the order they were asked for. */
function onAudio(event: ReadAloudAudio): void {
	const current = run;
	if (current === null || !event.id.startsWith(`${current.id}-`)) return; // a stopped one's
	if (event.ok === false) {
		fail(event.detail || "The voice could not read this reply.");
		return;
	}
	if (!event.audio_b64) {
		pieceDone(current);
		return;
	}
	const output = wake();
	const heard = samples(event.audio_b64);
	const buffer = output.createBuffer(1, heard.length, SAMPLE_RATE);
	buffer.copyToChannel(heard, 0);
	const source = output.createBufferSource();
	source.buffer = buffer;
	source.connect(output.destination);
	source.onended = () => {
		current.playing.delete(source);
		pieceDone(current);
	};
	current.playing.add(source);
	const at = Math.max(output.currentTime, current.until);
	source.start(at);
	current.until = at + buffer.duration;
	readAloud.speaking = true;
}

function onVoice(voice: ReadAloudInfo | null): void {
	readAloud.voice = voice;
	if (voice?.status !== "ready" || wanted === null) return;
	const { messageId, markdown } = wanted;
	dismissReadAloud();
	play(messageId, markdown);
}

function receive(event: DaemonEventUnion): void {
	if (event.type === "read_aloud_audio") onAudio(event);
	else if (event.type === "read_aloud_state") onVoice(event.read_aloud);
	else if (event.type === "setup_state") onVoice(event.read_aloud ?? null);
}

/** Listen for the window's life. Returns the stop. */
export function startReadAloud(): () => void {
	const offEvents = onEvent(receive);
	const offConnection = onConnectionState((state) => {
		// What was asked for on a dropped connection never comes.
		if (state !== "connected" && run !== null) {
			fail("The connection to your computer dropped, so reading stopped.");
		}
	});
	const offChat = $effect.root(() => {
		$effect(() => {
			void chat.sessionId;
			return () => {
				stopReadAloud(); // its button went with the chat
				dismissReadAloud();
			};
		});
	});
	return () => {
		offEvents();
		offConnection();
		offChat();
	};
}
