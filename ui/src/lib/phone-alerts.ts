// Alerts from this computer, in the phone app (TD-5599).
//
// The Android app keeps its own connection for them, also while this page is
// closed. The page has the switch in Settings and opens the chat a notice was
// tapped for.
//
// The app injects `TstDeskAlerts` into every frame, an artifact's too. So the
// page only says that there is something to ask, and the app then asks the
// main frame what the person pressed.

/** What the app says. `line` is how the connection stands, in the app's own words. */
export interface PhoneAlerts {
	on: boolean;
	/** Android lets the app show notices. */
	notices: boolean;
	/** Android lets the app run in the background. */
	background: boolean;
	line: string;
}

export type PhoneAlertsWish = "on" | "off" | "notices" | "background";

interface AlertsScope {
	/** The Android app's side. No other host has it, nor has an older app. */
	TstDeskAlerts?: { asked?: () => void };
	__tstDeskAlerts?: () => PhoneAlertsWish | "";
	__tstDeskOnAlerts?: (told: unknown) => void;
	__tstDeskOnOpenChat?: (sessionId: unknown) => void;
}

function told(raw: unknown): PhoneAlerts | null {
	if (typeof raw !== "object" || raw === null) return null;
	const { on, notices, background, line } = raw as Record<string, unknown>;
	if (typeof on !== "boolean" || typeof notices !== "boolean" || typeof background !== "boolean") return null;
	return { on, notices, background, line: typeof line === "string" ? line : "" };
}

/** Follow the switch while Settings shows it. Null without the app around the page. */
export function followPhoneAlerts(
	changed: (alerts: PhoneAlerts) => void,
	win: Window = window,
): { want: (wish: PhoneAlertsWish) => void; stop: () => void } | null {
	const scope = win as Window & AlertsScope;
	const app = scope.TstDeskAlerts;
	if (typeof app?.asked !== "function") return null;
	let wish: PhoneAlertsWish | "" = "";
	const answer = (): PhoneAlertsWish | "" => {
		const now = wish;
		wish = "";
		return now;
	};
	const hear = (raw: unknown): void => {
		const alerts = told(raw);
		if (alerts !== null) changed(alerts);
	};
	scope.__tstDeskAlerts = answer;
	scope.__tstDeskOnAlerts = hear;
	app.asked();
	return {
		want: (next) => {
			wish = next;
			app.asked?.();
		},
		stop: () => {
			if (scope.__tstDeskAlerts === answer) delete scope.__tstDeskAlerts;
			if (scope.__tstDeskOnAlerts === hear) delete scope.__tstDeskOnAlerts;
		},
	};
}

/** Hear which chat a tapped notice is about. One tapped before the page was there comes now. */
export function onAlertTapped(open: (sessionId: string) => void, win: Window = window): () => void {
	const scope = win as Window & AlertsScope;
	const hear = (sessionId: unknown): void => {
		if (typeof sessionId === "string" && sessionId !== "") open(sessionId);
	};
	scope.__tstDeskOnOpenChat = hear;
	scope.TstDeskAlerts?.asked?.();
	return () => {
		if (scope.__tstDeskOnOpenChat === hear) delete scope.__tstDeskOnOpenChat;
	};
}
