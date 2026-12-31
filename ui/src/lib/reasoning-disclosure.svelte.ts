// Disclosure state for a message's reasoning block (TD-1902).
//
// Module-level rather than component-level because `MessageList` windows its
// rows (@tanstack/svelte-virtual): a row scrolled out of view is destroyed,
// so component state would reset every time it came back — and the rows are
// keyed by virtual index, not by message id, so a recycled component could
// carry another message's fold state. Holding it here, keyed by id, makes
// both cases impossible rather than unlikely.
//
// Reactive (`$state`) so the component can read the rule directly in a
// `$derived` and re-render on a toggle, with no local mirror to drift.
// Rules stay pure functions over a narrow input, so they unit-test without
// a DOM or a component.
//
// Two things decide whether a block is open, in this order:
//
//   1. An explicit toggle by the user. It wins forever after — a reader who
//      opened a thought to read it should not have it shut under them by the
//      first content token arriving.
//   2. Otherwise: open while the thinking is the live thing, closed once the
//      answer has started. Reasoning is the only sign of life a thinking
//      model gives for minutes, and it is noise the moment it isn't.

// Never import from ./chat-store here: it imports this module for
// resetDisclosures, and the cycle leaves one side undefined at init.
import { ASK_HELD, CUT, HELD_BACK, NOT_BEGUN, NOT_RUN } from "./chat-message";
import { formatDuration } from "./duration";
import { toolTarget } from "./tool-step";

/** Explicit user toggles, keyed by message id. Absent = never touched. */
const toggles = $state<Record<string, boolean>>({});

/** The subset of a chat message this module reasons about. Narrow on
 *  purpose: it keeps the rules testable without building a whole message. */
export interface ReasoningState {
  id: string;
  reasoning?: string;
  /** Set once the answer begins, or once the turn is sealed. Undefined
   *  means the thinking is still streaming. */
  reasoningMs?: number;
}

export function hasReasoning(message: ReasoningState): boolean {
  return message.reasoning !== undefined && message.reasoning !== "";
}

/** True while this message's thinking is still arriving. */
export function isThinkingLive(message: ReasoningState): boolean {
  return hasReasoning(message) && message.reasoningMs === undefined;
}

export function isExpanded(message: ReasoningState): boolean {
  const explicit = toggles[message.id];
  if (explicit !== undefined) return explicit;
  return isThinkingLive(message);
}

/** Record a user toggle. Returns the new state so callers can avoid a
 *  second lookup. */
export function toggle(message: ReasoningState): boolean {
  const next = !isExpanded(message);
  toggles[message.id] = next;
  return next;
}

/** Drop remembered toggles. Called when the pane rebinds to another
 *  session: message ids restart at m1, so a stale entry would otherwise
 *  decide the disclosure state of an unrelated message. */
export function resetDisclosures(): void {
  for (const id of Object.keys(toggles)) delete toggles[id];
}

/** The disclosure's label. Live thinking has no duration to report yet —
 *  the elapsed clock belongs to the Working line, which is still running
 *  at that point, and two clocks disagreeing by a frame reads as a bug. */
export function thoughtLabel(message: ReasoningState): string {
  if (message.reasoningMs === undefined) return "Thinking";
  return `Thought for ${formatDuration(message.reasoningMs / 1000)}`;
}

// ── One step's thinking (TD-5470) ───────────────────────────────────────
//
// A row's thinking is split into steps, each an ordered part beside the
// tool calls and text it led to. Each folds on its own: open while it is
// the live thing, closed once its step moved on, and a user toggle wins,
// as for the row-wide block above. Keyed by the part's place on the row,
// which only ever grows at the end (a retract cuts the end back).

/** The subset of a thinking part this module reasons about. */
export interface ThinkingFoldState {
  text: string;
  /** Set once the step moved on, or the row was sealed. */
  ms?: number;
  /** Nothing but what the agent wrote for the app (TD-5607). */
  forApp?: boolean;
}

function thinkingKey(messageId: string, index: number): string {
  return `${messageId}:think:${index}`;
}

/** True while this step's thinking is still arriving. A sealed row's never is. */
export function isThinkingPartLive(part: ThinkingFoldState, rowComplete: boolean): boolean {
  return !rowComplete && part.ms === undefined;
}

export function isThinkingPartExpanded(
  messageId: string,
  index: number,
  part: ThinkingFoldState,
  rowComplete: boolean,
): boolean {
  const explicit = toggles[thinkingKey(messageId, index)];
  if (explicit !== undefined) return explicit;
  return isThinkingPartLive(part, rowComplete);
}

export function toggleThinkingPart(
  messageId: string,
  index: number,
  part: ThinkingFoldState,
  rowComplete: boolean,
): boolean {
  const next = !isThinkingPartExpanded(messageId, index, part, rowComplete);
  toggles[thinkingKey(messageId, index)] = next;
  return next;
}

/** "Thinking" while live, then how long it ran. */
export function thinkingPartLabel(part: ThinkingFoldState): string {
  if (part.forApp) return "Thought";
  if (part.ms === undefined) return "Thinking";
  return `Thought for ${formatDuration(part.ms / 1000)}`;
}

/** True when the row keeps its thinking as ordered parts, so the row-wide
 *  block above the answer is not drawn too. A row built before TD-5470 (or
 *  restored from a snapshot of one) has the text only, and keeps it. */
export function hasThinkingParts(message: { parts?: readonly { kind: string }[] }): boolean {
  return message.parts?.some((part) => part.kind === "reasoning") ?? false;
}

// ── Tool-call folds (TD-1902 remaining criterion) ──────────────────────
//
// Same toggle map, different key. A tool-heavy turn would otherwise dump
// every call into the transcript; the disclosure is the resting state,
// open only while the call has no result yet.
//
// "No result yet" is not enough on its own. A restart that cuts a call off
// seals the turn with turn_complete and never logs a tool_result for it,
// live or on replay, so the status stays unset for good. The row says
// which: a call on a finished (complete) row will never run again, so it
// is never live, whatever tool it is (TD-5144).

export interface ToolFoldState {
  toolCallId: string;
  name: string;
  status?: "success" | "error";
  /** The call's arguments; a delegate or workflow fold names its job from them. */
  arguments?: Record<string, unknown>;
  /** Why it came back as an error, when the engine named it. */
  errorCode?: string | null;
  waitsFor?: "goal" | null;
}

function toolKey(messageId: string, toolCallId: string): string {
  return `${messageId}:tool:${toolCallId}`;
}

/** True while the call runs: no result yet and its row's turn not over.
 *  `rowComplete` is required so no caller can forget the row. */
export function isToolLive(block: ToolFoldState, rowComplete: boolean): boolean {
  return !rowComplete && block.status === undefined;
}

/** `asked`: a card on the page asks about this very call and says what it
 *  says, so the step rests folded though it is live (TD-5567). */
export function isToolExpanded(
  messageId: string,
  block: ToolFoldState,
  rowComplete: boolean,
  asked = false,
): boolean {
  const explicit = toggles[toolKey(messageId, block.toolCallId)];
  if (explicit !== undefined) return explicit;
  return !asked && isToolLive(block, rowComplete);
}

export function toggleTool(
  messageId: string,
  block: ToolFoldState,
  rowComplete: boolean,
  asked = false,
): boolean {
  const next = !isToolExpanded(messageId, block, rowComplete, asked);
  toggles[toolKey(messageId, block.toolCallId)] = next;
  return next;
}

function runKey(messageId: string, runId: string): string {
  return `${messageId}:run:${runId}`;
}

/** A run of calls folded into one row (TD-5522): shut until opened. */
export function isRunExpanded(messageId: string, runId: string): boolean {
  return toggles[runKey(messageId, runId)] ?? false;
}

export function toggleRun(messageId: string, runId: string): boolean {
  const next = !isRunExpanded(messageId, runId);
  toggles[runKey(messageId, runId)] = next;
  return next;
}

export function toolLabel(block: ToolFoldState): string {
  let name = block.name;
  if (block.waitsFor === "goal") name += " waiting for the goal first";
  else if (block.errorCode === HELD_BACK) name += " not run yet";
  else if (block.errorCode === ASK_HELD) name += " asked at the end";
  else if (block.errorCode === NOT_RUN || block.errorCode === NOT_BEGUN) name += " not run";
  else if (block.errorCode === CUT) name += " cut off";
  else if (block.status === "error") name += " failed";
  // What the call works on (TD-5195, TD-5522): a path, a command, "3 tasks".
  const detail = toolTarget(block.name, block.arguments);
  return detail === "" ? name : `${name} · ${detail}`;
}
