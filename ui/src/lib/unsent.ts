// What the window says when an action never left it (ERRORS-05, TD-5536).
//
// Every message goes through one door, ProtocolClient.send, and that door is
// shut while the engine is away. An action that met it used to vanish: a
// budget looked saved, a kill switch looked engaged. A new message type is
// told by default; the two lists below are the ones that are not.

import type { NoticeSpec } from "./error-copy";
import type { ClientMessageUnion } from "./protocol";

type MessageType = ClientMessageUnion["type"];

/** Asked by the window, not by the person: it asks again once connected. */
const BY_THE_WINDOW: readonly MessageType[] = [
	"attach",
	"cancel_pairing",
	"check_presets",
	"design_hit_test",
	"detach",
	"extract_attachment",
	"get_audit_rows",
	"get_charter",
	"get_code_feed",
	"get_config_editor",
	"get_hooks",
	"get_instruction_stack",
	"get_preset_roles",
	"get_setup_state",
	"get_undo_size",
	"get_usage",
	"list_artifacts",
	"list_commands",
	"list_grok_extensions",
	"list_grok_sessions",
	"list_instructions",
	"list_job_runs",
	"list_job_templates",
	"list_jobs",
	"list_machines",
	"list_memory",
	"list_pins",
	"list_policy_rules",
	"list_sessions",
	"reach_server",
	"read_artifact_chunk",
	"search_sessions",
	"stop_read_aloud",
];

/** Told where it was done: on the card, the row or the form itself. */
const TOLD_IN_PLACE: readonly MessageType[] = [
	"add_machine",
	"add_model",
	"answer_held_asks",
	"answer_question",
	"browser_import_file_delete",
	"browser_login_remove",
	"browser_logins_import",
	"browser_logins_list",
	"compact_context",
	"dismiss_schedule_proposal",
	"export_audit",
	"export_usage",
	"free_up_undo",
	"import_mcp_servers",
	"list_endpoint_models",
	"plan_support_bundle",
	"preview_mcp_import",
	"preview_restore_files",
	"read_aloud",
	"reset_config_value",
	"restore_files",
	"review_plan",
	"run_diagnostics",
	"save_support_bundle",
	"scan_local_servers",
	"set_config_value",
	"start_pairing",
	"steering_accept",
	"steering_edit",
	"steering_reject",
	"submit_line_comments",
	"transcribe",
	"user_message",
	"validate_api_key",
];

const QUIET: ReadonlySet<MessageType> = new Set([...BY_THE_WINDOW, ...TOLD_IN_PLACE]);

/** The notice for *msg*, which was not sent; null when nobody needs one. */
export function unsentNotice(msg: ClientMessageUnion): NoticeSpec | null {
	if (QUIET.has(msg.type)) return null;
	// A job the agent proposed is saved from its card, which says so itself.
	if (msg.type === "save_job" && msg.proposal_id) return null;
	return {
		severity: "toast",
		title: "Not done",
		body: "TST Desk isn't connected to its background service, so that was not done. Try again once it reconnects.",
	};
}
