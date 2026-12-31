import { fileURLToPath } from 'node:url';
import { svelte } from '@sveltejs/vite-plugin-svelte';
import { defineConfig } from 'vitest/config';

export default defineConfig({
	// Svelte plugin so *.svelte.ts rune modules (e.g. session-status.svelte.ts,
	// TD-1006) resolve and compile in the test pipeline; without it vitest
	// can't load $state-bearing modules.
	plugins: [svelte()],
	test: {
		include: ['src/**/*.test.ts'],
		environment: 'node',
		// A chat message's own styles are read as text (`?inline`) into its
		// shadow root (CHAT-01); processed here so tests see what ships.
		css: { include: [/markdown-body\.css/, /hljs-theme\.css/, /looks\/message\.css/, /katex\.min\.css/] }
	},
	// Test-mode component mounting (TD-1404 bench) needs svelte's client
	// build: the default node resolution picks the server build, whose
	// mount() throws. Vitest-only file — the app build reads vite.config.
	resolve: {
		conditions: ['browser'],
		// SvelteKit's virtual module, which a mounted route imports (TD-5427).
		alias: { '$app/state': fileURLToPath(new URL('./src/test-stubs/app-state.ts', import.meta.url)) }
	}
});