<script lang="ts">
	// A list or map of groups (TD-5203): models, hooks, language servers,
	// local servers, a tier's backups. Each entry is a collapsible card;
	// Remove asks once more before it goes. A new list item is filled in
	// through its form and appended; the form stays open, with what was typed,
	// until the daemon has written it. A map's entries are added on their own
	// page (models, MCP servers), and the note says which.
	import type { ConfigNode, JsonValue } from '../../protocol';
	import {
		configEditor,
		isLocked,
		isManagedPath,
		isOpen,
		resetConfigValue,
		saveConfigValue,
		setOpen,
	} from '../../config-editor.svelte.js';
	import { entryLabel, getAt, LOCKED_NOTE, pathKey, type ConfigPath } from '../../config-editor.js';
	import ManagedNote from '../ManagedNote.svelte';
	import Icon from '../Icon.svelte';
	import ConfigAddForm from './ConfigAddForm.svelte';
	import ConfigGroup from './ConfigGroup.svelte';
	import { question } from '../../looks/into-view.svelte.js';
	import { states } from '../../looks/parts';

	let {
		node,
		path,
		name,
		readonly = false,
		visible = null,
		flat = false,
	}: {
		node: ConfigNode;
		path: ConfigPath;
		name: string;
		readonly?: boolean;
		visible?: Set<string> | null;
		flat?: boolean;
	} = $props();

	const entryNode = $derived(node.items ?? node.entries);
	const def = $derived(configEditor.defs[entryNode?.ref ?? '']);
	const held = $derived(getAt(configEditor.values, path));
	const entries = $derived.by((): { key: string | number; value: JsonValue }[] => {
		if (Array.isArray(held)) return held.map((value, key) => ({ key, value }));
		if (held !== null && typeof held === 'object')
			return Object.entries(held).map(([key, value]) => ({ key, value }));
		return [];
	});
	const locked = $derived(isLocked(path));
	const managed = $derived(isManagedPath(path));
	const editable = $derived(
		!readonly && !locked && !managed && node.editable && configEditor.status === 'ready',
	);
	const idBase = $derived(
		'cfg-entries-' + path.map((p) => String(p).replace(/[^A-Za-z0-9_-]/g, '_')).join('--'),
	);
	let adding = $state(false);
	let confirming = $state<string | null>(null);
	/** The add or remove this card list sent last, for its save state. */
	let lastEdit = $state<ConfigPath | null>(null);
	const lastSave = $derived(lastEdit ? configEditor.saves[pathKey(lastEdit)] : undefined);
	/** The item the open form sent, until the daemon has written it. */
	let pendingAdd = $state<ConfigPath | null>(null);

	function title(entry: { key: string | number; value: JsonValue }): string {
		return typeof entry.key === 'string' ? entry.key : entryLabel(entry.value, `Item ${entry.key + 1}`);
	}

	$effect(() => {
		if (pendingAdd !== null && configEditor.saves[pathKey(pendingAdd)]?.state === 'saved') {
			adding = false;
			pendingAdd = null;
		}
	});

	function add(value: Record<string, JsonValue>): void {
		lastEdit = [...path, entries.length];
		pendingAdd = lastEdit;
		saveConfigValue(lastEdit, value);
	}

	function remove(key: string | number): void {
		confirming = null;
		lastEdit = [...path, key];
		resetConfigValue(lastEdit);
	}
</script>

<div
	class:cfg-group={!flat}
	data-part="config-group"
	role="group"
	aria-labelledby={flat ? undefined : `${idBase}-label`}
	aria-label={flat ? name : undefined}
>
	{#if !flat}
		<span id="{idBase}-label" class="cfg-label" data-part="config-label field-label">{name}</span>
		{#if node.description}<p class="cfg-hint" data-part="config-hint hint">{node.description}</p>{/if}
	{/if}
	{#if !node.editable && node.note}
		<p class="cfg-note" data-part="config-note hint">{node.note}</p>
	{/if}
	{#if configEditor.locked[pathKey(path)]}
		<p class="cfg-note" data-part="config-note hint">{LOCKED_NOTE}</p>
	{/if}
	{#if configEditor.managed[pathKey(path)]}
		<ManagedNote text={configEditor.managedNote} />
	{/if}
	{#each entries as entry (String(entry.key))}
		{@const entryPath = [...path, entry.key]}
		{@const open = visible !== null || isOpen(entryPath)}
		{@const entryEditable = editable && !isManagedPath(entryPath)}
		{#if visible === null || visible.has(pathKey(entryPath))}
			<div class="cfg-entry" data-part="config-entry">
				<div class="cfg-entry-head" data-part="config-entry-head">
					<button
						class="cfg-group-head"
						data-part="config-group-head row-button"
						type="button"
						aria-expanded={open}
						onclick={() => setOpen(entryPath, !open)}
					>
						<span class="cfg-chevron" data-part="config-chevron" class:cfg-chevron--open={open} data-state={open ? 'open' : undefined}><Icon name="chevron-right" size={12} /></span>
						<span>{title(entry)}</span>
					</button>
					{#if entryEditable && node.removable}
						{#if confirming === String(entry.key)}
							<span class="cfg-row" data-part="config-row" {@attach question}>
								<button class="cfg-button cfg-button--danger" data-part="config-button button button-danger" type="button" onclick={() => remove(entry.key)}
									>Remove</button
								>
								<button class="cfg-button" data-part="config-button button" data-autofocus type="button" onclick={() => (confirming = null)}>Keep</button>
							</span>
						{:else}
							<button
								class="cfg-button cfg-button--quiet"
								data-part="config-button button button-quiet"
								type="button"
								aria-label={`Remove ${title(entry)}`}
								onclick={() => (confirming = String(entry.key))}><Icon name="trash" size={12} /></button
							>
						{/if}
					{/if}
				</div>
				{#if open && entryNode}
					<div class="cfg-entry-body" data-part="config-entry-body">
						<ConfigGroup node={entryNode} path={entryPath} name={title(entry)} readonly={!entryEditable} {visible} flat />
					</div>
				{/if}
			</div>
		{/if}
	{:else}
		<p class="cfg-muted" data-part="config-muted">None yet.</p>
	{/each}
	{#if editable && node.addable && Array.isArray(held) && def}
		{#if adding}
			<ConfigAddForm
				{def}
				idPrefix={idBase}
				label={`Add to ${name}`}
				onsubmit={add}
				oncancel={() => {
					adding = false;
					pendingAdd = null;
				}}
			/>
		{:else}
			<div class="cfg-control" data-part="config-control">
				<button
					class="cfg-button"
					data-part="config-button button"
					type="button"
					aria-label={`Add to ${name}`}
					onclick={() => (adding = true)}
				>
					<Icon name="plus" size={12} /> Add
				</button>
			</div>
		{/if}
	{/if}
	{#if node.add_note}<p class="cfg-muted" data-part="config-muted">{node.add_note}</p>{/if}
	{#if node.remove_note}<p class="cfg-muted" data-part="config-muted">{node.remove_note}</p>{/if}
	{#if lastSave}
		<p
			class="cfg-status"
			data-part="config-status"
			class:cfg-status--saved={lastSave.state === 'saved'}
			class:cfg-status--error={lastSave.state === 'error'}
			data-state={states({ saved: lastSave.state === 'saved', error: lastSave.state === 'error' })}
			aria-live="polite"
		>
			{#if lastSave.state === 'saving'}Saving…{:else if lastSave.state === 'saved'}Saved{:else}{lastSave.message}{/if}
		</p>
	{/if}
</div>
