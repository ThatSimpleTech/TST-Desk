<script lang="ts">
	// One step's thinking, folded in its place among the row's tool calls
	// and text (TD-5470): open while it is the live thing, closed once its
	// step moved on. Chrome lives in Disclosure, as for tool folds.
	import type { ThinkingPart } from '../../chat-store';
	import {
		isThinkingPartExpanded,
		isThinkingPartLive,
		thinkingPartLabel,
		toggleThinkingPart,
	} from '../../reasoning-disclosure.svelte.js';
	import Disclosure from './Disclosure.svelte';
	import SpacedText from './SpacedText.svelte';

	let {
		messageId,
		index,
		part,
		complete,
	}: { messageId: string; index: number; part: ThinkingPart; complete: boolean } = $props();

	const live = $derived(isThinkingPartLive(part, complete));
	const expanded = $derived(isThinkingPartExpanded(messageId, index, part, complete));
	const label = $derived(thinkingPartLabel(part));
</script>

<Disclosure part="chat-thinking" {expanded} {live} {label} ontoggle={() => toggleThinkingPart(messageId, index, part, complete)}>
	<SpacedText text={part.text} />
</Disclosure>
