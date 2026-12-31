<script lang="ts">
	// The line at the foot of the window (TD-5567): the folder on the left, the
	// facts about the open chat on the right. Only Modern has it, after the
	// chat and the cards that ask something, so Tab and a screen reader meet it
	// where the eye does. On a phone it is one row, whatever stands in it
	// (foot-fit.ts).
	import { footFit } from '../foot-fit';
	import Facts from './Facts.svelte';
	import WorkspacePicker from './WorkspacePicker.svelte';

	interface Props {
		/** Directory picker, injectable for tests. Defaults to the Tauri dialog plugin. */
		pickDirectory?: () => Promise<string | null>;
	}
	let { pickDirectory }: Props = $props();
</script>

<div class="foot" data-part="foot" role="group" aria-label="Folder and status" {@attach footFit}>
	<WorkspacePicker {pickDirectory} />
	<div class="facts" data-part="facts">
		<Facts foot />
	</div>
</div>

<style>
	.foot {
		display: flex;
		align-items: center;
		justify-content: space-between;
		flex-shrink: 0;
		min-width: 0;
	}

	.facts {
		display: flex;
		align-items: center;
		min-width: 0;
	}
</style>
