<script lang="ts">
	// The left side of the set-up assistant: the lock, and the steps by name
	// (TD-5567). Only the Retro look has one; every other look counts the steps
	// with the dots. It repeats what the step's title says, so it is hidden
	// from a screen reader, as the dots are.
	import { AHEAD, bodyPath, MASCOT_HEIGHT, MASCOT_WIDTH, SHACKLE_PATH } from '../mascot';
	import { look } from '../looks/store.svelte.js';
	import { MODEL_STEPS, WIZARD_STEPS, onboarding, type ModelStep, type WizardStep } from '../onboarding.svelte.js';
	import { states } from '../looks/parts';

	const STEP: Record<WizardStep, string> = {
		welcome: 'Welcome',
		model: 'Add a model',
		workspace: 'Workspace',
		done: 'Ready',
	};
	const PART: Record<ModelStep, string> = {
		url: 'Server',
		key: 'Key',
		pick: 'Model',
		label: 'Name',
		test: 'Test',
	};

	const steps = $derived(onboarding.addOnly ? (['model'] as const) : WIZARD_STEPS);
	const at = $derived(steps.findIndex((step) => step === onboarding.step));
	const part = $derived(MODEL_STEPS.indexOf(onboarding.model.sub));
	const state = (i: number, now: number): string | undefined => states({ done: i < now, active: i === now });
	const lock = bodyPath({ ...AHEAD, shut: false });
</script>

{#if look.current === 'retro'}
<div data-part="wizard-side" aria-hidden="true">
	<svg data-part="wizard-lock" viewBox="0 0 {MASCOT_WIDTH} {MASCOT_HEIGHT}" width={MASCOT_WIDTH * 3} height={MASCOT_HEIGHT * 3} fill="currentColor" shape-rendering="crispEdges">
		<path d={SHACKLE_PATH} />
		<path d={lock} />
	</svg>
	<ul data-part="wizard-steps">
		{#each steps as step, i (step)}
			<li data-part="wizard-step" data-state={state(i, at)}>{STEP[step]}</li>
			{#if step === 'model' && i === at}
				{#each MODEL_STEPS as name, j (name)}
					<li data-part="wizard-step wizard-substep" data-state={state(j, part)}>{PART[name]}</li>
				{/each}
			{/if}
		{/each}
	</ul>
</div>
{/if}
