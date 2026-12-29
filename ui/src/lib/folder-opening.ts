// A folder is being opened (TD-5547).
//
// Every way to open one (the title bar's menu, a project, the first steps)
// ends in session-status's openWorkspace, and the session list is what waits
// for the chat the engine answers with. The list imports session-status, so
// the word goes through here.

let listener: ((path: string) => void) | null = null;

/** Called with the path once its open_workspace is out. Null to stop. */
export function onFolderOpening(handler: ((path: string) => void) | null): void {
  listener = handler;
}

export function folderOpening(path: string): void {
  listener?.(path);
}
