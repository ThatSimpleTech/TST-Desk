// The tools whose call starts worker runs (TD-5423): `delegate` (foreground
// or background) and `workflow`, whose tasks and checkers all name the
// workflow call as their parent. A worker's rows nest only under one of
// these: call ids repeat (`call_0`), so a later `fs_read` with the same id
// is not the call that started the run.
export const WORKER_TOOLS: ReadonlySet<string> = new Set(["delegate", "workflow"]);

export function startsWorkers(tool: unknown): boolean {
  return typeof tool === "string" && WORKER_TOOLS.has(tool);
}
