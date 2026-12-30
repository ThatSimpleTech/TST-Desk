<script lang="ts">
	// The agent waits for a background command, a file or a time, and goes on by itself
	// (TD-5602). Go on now ends the wait and leaves the command running.
	import type { TurnWaitsFor } from "../../protocol";
	import { goOnNow } from "../../chat-store.svelte.js";
	import { agentWaitLine, agentWaitTitle } from "../../agent-wait";
	import WaitCard from "./WaitCard.svelte";

	let { waiting }: { waiting: TurnWaitsFor } = $props();

	let pressed: TurnWaitsFor | null = $state.raw(null);

	function goOn(): void {
		if (goOnNow()) pressed = waiting;
	}
</script>

<WaitCard
	title={agentWaitTitle(waiting, Date.now())}
	body={agentWaitLine(waiting)}
	action="Go on now"
	pressed={pressed === waiting}
	onpress={goOn}
/>
