<script lang="ts">
	// The turn waits for its model server and goes on by itself. This stands
	// where the failure card would.
	import type { ProviderWait } from "../../protocol";
	import { tryServerNow } from "../../chat-store.svelte.js";
	import { SERVER_WAIT, waitLines } from "../../server-wait";
	import WaitCard from "./WaitCard.svelte";

	let { waiting }: { waiting: ProviderWait } = $props();

	let now = $state(Date.now());
	$effect(() => {
		const tick = setInterval(() => (now = Date.now()), 1000);
		return () => clearInterval(tick);
	});

	/** The wait Try now was pressed in, by its next try: a later one is new. */
	let pressed: string | null = $state(null);
	const trying = $derived(pressed === waiting.next_try || now >= Date.parse(waiting.next_try));
	const lines = $derived(waitLines(waiting, now, trying));

	function tryNow(): void {
		if (tryServerNow()) pressed = waiting.next_try;
	}
</script>

<WaitCard title={SERVER_WAIT} body={lines.body} past={lines.past} action="Try now" pressed={trying} onpress={tryNow} />
