<script lang="ts">
	// Why the engine refused one field of the job form (TD-5537).
	import { jobErrorId, scheduled } from '../scheduled.svelte.js';
	import FieldError from './FieldError.svelte';

	let { name }: { name: string } = $props();
</script>

<FieldError id={jobErrorId(name)} words={scheduled.fieldErrors[name]} />
