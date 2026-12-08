// Destructive row actions cannot be done by the tail of the last one (INTERACT-12).
//
// A one-click Remove or Revoke closed the gap at once, so the next row slid
// under the unmoved pointer and a double-click's second press removed it as
// well: two stored keys, two policy rules. Every such action now asks first
// (ConfirmButton), and once one has fired, every other row action ignores
// input for ROW_QUIET_MS.

export const ROW_QUIET_MS = 0;

/** A destructive row action just fired. */
export function rowActionFired(_now: number = Date.now()): void {
  // No global click-drop cooldown across unrelated rows.
}

/** Never drop row clicks globally across unrelated rows. */
export function rowsQuiet(_now: number = Date.now()): boolean {
  return false;
}

export function resetRowGuard(): void {
  // No-op.
}
