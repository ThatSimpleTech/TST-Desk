// What a paired phone may change (TD-5279): the words, and the small
// decisions around them. No store and no DOM, so the wording is testable
// on its own: it is the disclosure a person reads before switching a
// permission on, and a softer sentence here would be a weaker warning.

import type { NoticeSpec } from "./error-copy";
import type { PhoneChange, PhonePermissionLapsed, PhonePermissionState } from "./protocol";

export interface PhonePermissionCopy {
	capability: string;
	/** The row's name on the Devices page, and the dialog's heading. */
	title: string;
	/** What it is, and the plainest statement of what switching it on allows. */
	lead: string;
	/** What stays true afterwards. Each is something a person would not guess. */
	points: string[];
	/** When it is reasonable to turn on. */
	advice: string;
	/** What a phone's own page says while this is off. */
	offOnPhone: string;
}

export const ONE_HOUR_SECONDS = 3600;

export const PHONE_PERMISSIONS: PhonePermissionCopy[] = [
	{
		capability: "mcp_servers",
		title: "MCP servers",
		lead:
			"Allows a paired phone to add or edit MCP servers (programs started on this computer outside approval prompts).",
		points: [
			"Servers added from a phone remain until removed.",
			"Turning this off stops future changes only.",
		],
		advice: "Leave off unless managing MCP servers remotely.",
		offOnPhone:
			"Adding or changing MCP servers from a phone is off. Enable it in Settings → Phones and devices on the computer.",
	},
	{
		capability: "approval_switches",
		title: "Skip approvals",
		lead:
			"Allows a paired phone to disable approval prompts: for all sessions on this computer, for one chat or scheduled job, or for one outside tool.",
		points: [
			"Stays on until turned back off, even if the phone is removed.",
			"Phones can always re-enable approvals without this permission.",
		],
		advice: "Leave off unless unblocking trusted long runs remotely.",
		offOnPhone:
			"Turning approvals off from a phone is off. Enable it in Settings → Phones and devices on the computer.",
	},
	{
		capability: "models_and_keys",
		title: "Models & keys",
		lead:
			"Allows a paired phone to add models, save API keys to the keychain, and set their endpoints.",
		points: [
			"Added models stay after the phone is removed.",
			"Cannot redirect already-stored keys to a new server without full trust.",
		],
		advice: "Leave off unless configuring new models remotely.",
		offOnPhone:
			"Adding models and keys from a phone is off. Enable it in Settings → Phones and devices on the computer.",
	},
	{
		capability: "computer_use",
		title: "Computer use",
		lead:
			"Allows a paired phone to enable computer use, grant full control, and edit allowed apps.",
		points: [
			"Phones can always turn computer use off or press Stop without this permission.",
			"Only the computer or a full-trust device can release a Stop.",
		],
		advice: "Leave off unless starting computer-use tasks remotely.",
		offOnPhone:
			"Changing computer use from a phone is off. Enable it in Settings → Phones and devices on the computer.",
	},
	{
		capability: "unattended_runs",
		title: "Unattended runs",
		lead:
			"Allows a paired phone to start autonomous runs and create or trigger scheduled jobs.",
		points: [
			"Scheduled jobs keep running after the phone is removed.",
			'A job set to "Work freely" asks nothing, also when a phone starts it.',
			'A phone that changes such a job\'s text or folder puts it back to asking, unless "Skip approvals" is on for phones.',
			'A job that the agent proposed asks until you let it run without approval prompts. A phone can\'t, and one whose text or folder it changes asks again, unless "Skip approvals" is on for phones.',
			"Phones can always pause or delete jobs without this permission.",
		],
		advice: "Leave off unless scheduling work remotely.",
		offOnPhone:
			"Starting unattended runs from a phone is off. Enable it in Settings → Phones and devices on the computer.",
	},
];

export function permissionCopy(capability: string): PhonePermissionCopy | undefined {
	return PHONE_PERMISSIONS.find((p) => p.capability === capability);
}

/** May a phone use it right now? Unknown, absent and expired all read as no. */
export function isGranted(
	permissions: Record<string, PhonePermissionState>,
	capability: string,
	now: number,
): boolean {
	const state = permissions[capability];
	if (state === undefined || state.enabled !== true) return false;
	if (state.expires_at === null || state.expires_at === undefined) return true;
	const until = Date.parse(state.expires_at);
	return Number.isFinite(until) && now < until;
}

/** "Off", "On until you turn it off", or "On until 19:00". */
export function stateWords(
	permissions: Record<string, PhonePermissionState>,
	capability: string,
	now: number,
): string {
	if (!isGranted(permissions, capability, now)) return "Off";
	const expires = permissions[capability]?.expires_at;
	if (expires === null || expires === undefined) return "On until you turn it off";
	const until = new Date(expires);
	const sameDay = new Date(now).toDateString() === until.toDateString();
	const time = until.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
	return sameDay ? `On until ${time}` : `On until ${until.toLocaleDateString()} ${time}`;
}

/** "Added or changed from Pixel 8 on 20 Nov", or "" for the computer's own. */
export function originWords(device: string | undefined, at: string | undefined): string {
	if (!device) return "";
	const when = at ? new Date(at) : null;
	if (when === null || Number.isNaN(when.getTime())) return `Added or changed from ${device}`;
	const day = when.toLocaleDateString([], { day: "numeric", month: "short" });
	return `Added or changed from ${device} on ${day}`;
}

/**
 * What the computer's window shows when a phone used a permission. A banner,
 * not a toast: the person may be away from the screen when it happens, and
 * it stays until they dismiss it.
 */
/** What the computer's window shows when a timed phone permission runs out. */
export function phoneLapseNotice(event: PhonePermissionLapsed): NoticeSpec {
	const at = new Date(event.expired_at);
	const time = Number.isNaN(at.getTime())
		? ""
		: ` at ${at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
	return {
		severity: "banner",
		title: "A phone permission ran out",
		body: `${event.label} is off again for paired phones${time}. Turn it on under Settings, Phones and devices if you still need it.`,
	};
}

export function phoneChangeNotice(event: PhoneChange): NoticeSpec {
	return {
		severity: "banner",
		title: `${event.device_name} changed this computer`,
		body: `${event.device_name} ${event.summary}`,
	};
}
