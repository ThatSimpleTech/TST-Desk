<script lang="ts">
	// A boolean key (TD-5203): a switch that saves on click. A key that may
	// be left unset (a tier's vision, TD-5435) says "Not set" until it is
	// turned on or off: unset is its own setting, not Off.
	import type { JsonValue } from '../../protocol';
	import { look } from '../../looks/store.svelte.js';

	let {
		id,
		value,
		disabled,
		nullable = false,
		onsave,
	}: {
		id: string;
		value: JsonValue | undefined;
		disabled: boolean;
		nullable?: boolean;
		onsave: (value: JsonValue) => void;
	} = $props();

	const on = $derived(value === true);
	const unset = $derived(nullable && (value === null || value === undefined));
</script>

<!-- Modern's switch shows no words, and unset looks like Off (TD-5567). -->
{#if look.current === 'modern' && unset}<span class="cfg-unit" data-part="config-unit" aria-hidden="true">Not set</span>{/if}
<button
	{id}
	class="cfg-button"
	data-part="config-switch switch"
	class:cfg-button--on={on}
	data-state={on ? 'on' : 'off'}
	type="button"
	role="switch"
	aria-labelledby={`${id}-label`}
	aria-checked={on}
	{disabled}
	onclick={() => onsave(!on)}>{on ? 'On' : unset ? 'Not set' : 'Off'}</button
>
