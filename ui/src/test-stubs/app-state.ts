// SvelteKit's `$app/state` for vitest, which runs without the SvelteKit
// plugin. Only what a mounted route reads.
export const page = { url: new URL("tauri://localhost/") };
