// A turn that waits for its model server, in words.
//
// The engine spends its short tries first ("Trying again (2 of 6)"). Then the
// turn waits and asks the server again by itself, for as long as that takes:
// a card takes the failure's place, and the list, the title bar, a banner and
// a screen reader say it with the same words.

import type { ProviderWait } from "./protocol";

export const SERVER_WAIT = "Waiting for the model server";
export const GOES_ON = "The work goes on by itself when it answers.";

/** After this long the card also says since when. */
const LONG_MS = 60 * 60 * 1000;

/** "10:45 AM", with the day when it is not today's. */
export function waitClock(at: number, now: number): string {
  const when = new Date(at);
  const time: Intl.DateTimeFormatOptions = { hour: "2-digit", minute: "2-digit" };
  if (when.toDateString() === new Date(now).toDateString()) return when.toLocaleTimeString([], time);
  return when.toLocaleString([], { month: "short", day: "numeric", ...time });
}

export interface WaitLines {
  /** What failed, that the work goes on, and when the server is asked next. */
  body: string;
  /** How often it was tried, and since when once the wait is a long one. */
  past: string;
}

/** The card's two lines. `trying`: the server is being asked now. */
export function waitLines(waiting: ProviderWait, now: number, trying: boolean): WaitLines {
  const next = trying ? "Trying again now." : `Next try at ${waitClock(Date.parse(waiting.next_try), now)}.`;
  const tries = waiting.tries === 1 ? "1 try so far." : `${waiting.tries} tries so far.`;
  const since = Date.parse(waiting.since);
  return {
    body: [waiting.failure, GOES_ON, next].join(" ").trim(),
    past: now - since >= LONG_MS ? `${tries} Waiting since ${waitClock(since, now)}.` : tries,
  };
}
