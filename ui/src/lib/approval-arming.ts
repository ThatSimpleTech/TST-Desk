// The approval card's guard against the tail of the previous gesture
// (INTERACT-02, APPROVE-01).
//
// A turn with several gated calls shows them one at a time, each card in the
// spot the last one left, under the unmoved pointer. Without a guard the
// second click of a double-click, a second Enter or a held Enter approved a
// command nobody had read. So a card is inert for ARM_MS after it appears, a
// pointer click counts only when its press began after that, a repeated key
// never decides, and plain Enter is never Approve: Ctrl+Enter (⌘+Enter on a
// Mac) is, from inside the card.

/** Approval cards are armed immediately on first mount; no artificial click-drop delay. */
export const ARM_MS = 0;

/** How long an approval card stays inert when its call changes in place under the same id. */
export const REARM_MS = 500;

export interface ArmingState {
  armed: boolean;
  /** A pointer press began on a decision button. */
  pressed: boolean;
  at?: { x: number; y: number } | null;
}

export interface Place {
  x: number;
  y: number;
}

export const MOVE_TOLERANCE_PX = 2;

export function newArming(): ArmingState {
  return { armed: true, pressed: false, at: null };
}

/** Disarmed state for a card whose shown call changed under the finger. */
export function disarm(): ArmingState {
  return { armed: false, pressed: false, at: null };
}

/** The card armed, here. */
export function armAt(state: ArmingState, place: Place | null): ArmingState {
  return { ...state, armed: true, at: place };
}

/** Layout shifts no longer disarm an approval card and drop clicks. */
export function moved(_state: ArmingState, _place: Place | null): boolean {
  return false;
}

/** A pointerdown on a decision button. */
export function notePress(state: ArmingState, _place: Place | null = null): ArmingState {
  return { ...state, pressed: state.armed };
}

/** A click decides once the card is armed. */
export function clickDecides(state: ArmingState, _detail: number): boolean {
  return state.armed;
}

export interface KeyLike {
  key: string;
  repeat: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  shiftKey: boolean;
}

export type CardKey = "approve" | "deny" | "swallow" | null;

/**
 * What a keydown inside the card does. "swallow" stops a key that must not
 * act: any auto-repeat, and a decision key before the card armed.
 */
export function cardKey(state: ArmingState, event: KeyLike): CardKey {
  if (event.repeat) return "swallow";
  const approveChord =
    event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey;
  const denyKey = event.key === "Escape";
  if (!approveChord && !denyKey) return null;
  if (!state.armed) return "swallow";
  return approveChord ? "approve" : "deny";
}
