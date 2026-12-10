// Pure helpers for the project home's Memory column (TD-2601).

export interface MemoryFile {
	path: string;
	name: string;
	content: string;
}

/** Empty-state copy when no memory files exist yet. */
export function memoryEmptyCopy(): string {
	return "No memory yet. End a chat to distill project notes.";
}

/** Locality copy — this folder, this machine. Never "sync". */
export function memoryLocalCopy(): string {
	return "Stored locally in this folder.";
}
