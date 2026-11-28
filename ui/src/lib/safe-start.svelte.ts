// A safe start (CHAT-01, audit): open without reopening the last chat.
//
// A message that broke the window came back on every launch, because the
// newest chat is bound again at start. A safe start leaves the pane on New
// chat until the person picks a chat. It is asked for from the command
// palette (Ctrl/⌘+K still works over a broken window), which reloads with
// a one-shot flag, or with `?safe` in the window's address.

const FLAG = "tst-desk.safe-start";

export const safeStart = $state({ active: false });

interface Storage {
	getItem(key: string): string | null;
	setItem(key: string, value: string): void;
	removeItem(key: string): void;
}

function storage(): Storage | null {
	try {
		return typeof localStorage === "undefined" ? null : localStorage;
	} catch {
		return null;
	}
}

function read(store: Storage | null): boolean {
	try {
		const asked = store?.getItem(FLAG) === "1";
		if (asked) store?.removeItem(FLAG);
		return asked;
	} catch {
		return false;
	}
}

/** Read and use up the request. Call once, before the first session list. Never throws. */
export function beginSafeStart(search = typeof location === "undefined" ? "" : location.search): boolean {
	let inAddress = false;
	try {
		inAddress = new URLSearchParams(search).has("safe");
	} catch {
		inAddress = false;
	}
	safeStart.active = read(storage()) || inAddress;
	return safeStart.active;
}

/** The person picked a chat: safe start has done its job. */
export function endSafeStart(): void {
	safeStart.active = false;
}

/**
 * Reload now, into a safe start. Where the one-shot flag cannot be kept
 * (storage blocked or full), the address carries it instead.
 */
export function restartSafely(
	reload: () => void = () => location.reload(),
	reloadSafe: () => void = () => location.assign(`${location.pathname}?safe`),
): void {
	const store = storage();
	try {
		if (store === null) throw new Error("no storage");
		store.setItem(FLAG, "1");
	} catch {
		reloadSafe();
		return;
	}
	reload();
}

/** True when the pane must not bind a chat by itself: a safe start, nothing bound yet. */
export function holdsAutoBind(currentId: string | null): boolean {
	return safeStart.active && currentId === null;
}
