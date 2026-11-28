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

/** How long a new card ignores input. */
export const ARM_MS = 400;

export interface ArmingState {
  armed: boolean;
  /** A pointer press began on a decision button after the card armed. */
  pressed: boolean;
  /**
   * Where the card was when it armed (INTERACT-02, audit). Two cards stack;
   * when the one above goes, this one slides up under the pointer already
   * armed, and the tail of a double-click approved it.
   */
  at?: { x: number; y: number } | null;
}

export interface Place {
  x: number;
  y: number;
}

/** How far a card may shift (subpixel layout, a scrollbar) and stay armed. */
export const MOVE_TOLERANCE_PX = 2;

export function newArming(): ArmingState {
  return { armed: false, pressed: false, at: null };
}

/** The card armed, here. */
export function armAt(state: ArmingState, place: Place | null): ArmingState {
  return { ...state, armed: true, at: place };
}

/** True when the card is no longer where it armed. */
export function moved(state: ArmingState, place: Place | null): boolean {
  const at = state.at;
  if (!state.armed || at == null || place == null) return false;
  return Math.abs(at.x - place.x) > MOVE_TOLERANCE_PX || Math.abs(at.y - place.y) > MOVE_TOLERANCE_PX;
}

/**
 * A pointerdown on a decision button. A card that moved since it armed is
 * disarmed: the press is ignored and the card arms again, ARM_MS later,
 * in its new place.
 */
export function notePress(state: ArmingState, place: Place | null = null): ArmingState {
  if (moved(state, place)) return newArming();
  return { ...state, pressed: state.armed };
}

/**
 * Whether a click on a decision button decides. `detail` is the click's
 * count: 0 for a keyboard activation of a button the person focused on
 * purpose, which needs no press.
 */
export function clickDecides(state: ArmingState, detail: number): boolean {
  if (!state.armed) return false;
  return detail === 0 || state.pressed;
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
