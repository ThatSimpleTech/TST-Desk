// What one tool call is doing, in a few words (TD-5522).
//
// Two readers: the call's fold in the chat, which keeps the tool's own name
// and adds its target ("fs_read · notes.txt"), and the status line, which
// says it plainly ("Reading notes.txt"). Both take the target from the call's
// own arguments; a tool this file does not know is named, never guessed at.

/** How much of a command, a query or a task is shown. */
export const TARGET_CHARS = 60;
/** How much of a delegate's task its fold shows when it names no agent. */
const TASK_CHARS = 40;

type Args = Record<string, unknown> | undefined;

function text(args: Args, key: string): string {
	const value = args?.[key];
	return typeof value === "string" ? value.replace(/\s+/g, " ").trim() : "";
}

function short(value: string, limit = TARGET_CHARS): string {
	return value.length > limit ? `${value.slice(0, limit).trimEnd()}…` : value;
}

/** A long path keeps its end, where the file's name is. */
function shortPath(path: string): string {
	return path.length > TARGET_CHARS ? `…${path.slice(-TARGET_CHARS)}` : path;
}

function host(url: string): string {
	try {
		return new URL(url).host || short(url);
	} catch {
		return short(url);
	}
}

/** The page a `browser_check` looks at, and in which sizes: its pictures are named by them. */
function pageAndSizes(args: Args): string {
	const open = text(args, "open");
	const page = /^https?:/i.test(open) ? host(open) : shortPath(open);
	const sizes = Array.isArray(args?.sizes) ? args.sizes.filter((s) => typeof s === "string") : [];
	if (page === "" || sizes.length === 0) return page;
	return `${page} at ${short(sizes.join(", "))}`;
}

/** What the call works on: a path, a command, a site, a query. "" when the
 *  tool has none, or this does not know the tool. */
export function toolTarget(name: string, args: Args): string {
	switch (name) {
		case "fs_read":
		case "fs_write":
		case "fs_edit":
		case "fs_list":
		case "send_file":
			return shortPath(text(args, "path"));
		case "fs_grep":
			return short(text(args, "pattern"));
		case "shell":
			return short(text(args, "command"));
		case "web_fetch":
			return host(text(args, "url"));
		case "web_search":
			return short(text(args, "query"));
		case "browser_check":
			return pageAndSizes(args);
		case "workflow": {
			if (!Array.isArray(args?.tasks)) return "";
			const n = args.tasks.length;
			return n === 1 ? "1 task" : `${n} tasks`;
		}
		case "delegate":
			return text(args, "agent") || short(text(args, "task"), TASK_CHARS);
		default:
			return "";
	}
}

/** The call as a plain step: "Running npm test". */
export function stepWords(name: string, args: Args): string {
	const target = toolTarget(name, args);
	const on = (verb: string, bare: string): string => (target === "" ? bare : `${verb} ${target}`);
	switch (name) {
		case "fs_read":
			return on("Reading", "Reading a file");
		case "fs_write":
			return on("Writing", "Writing a file");
		case "fs_edit":
			return on("Editing", "Editing a file");
		case "fs_list":
			return on("Listing", "Listing files");
		case "fs_grep":
			return target === "" ? "Searching the files" : `Searching the files for “${target}”`;
		case "shell":
			return on("Running", "Running a command");
		case "shell_job_output":
			return "Reading a command's output";
		case "wait_for":
			return "Waiting";
		case "shell_job_stop":
			return "Stopping a command";
		case "web_fetch":
			return on("Reading", "Reading a web page");
		case "web_search":
			return target === "" ? "Searching the web" : `Searching the web for “${target}”`;
		case "browser_check":
			return on("Checking", "Checking a page");
		case "task_list":
			return "Updating the to-do list";
		case "send_file":
			return on("Sending", "Sending a file");
		case "delegate":
			return target === "" ? "A helper is working" : `A helper is working: ${target}`;
		case "workflow":
			return target === "" ? "Helpers are working" : `Helpers are working on ${target}`;
		case "consult":
			return "Asking another model";
		case "ask_user":
			return "Asking you a question";
		case "exit_plan_mode":
			return "Showing you the plan";
		default:
			if (name.startsWith("browser_")) return "Using the browser";
			if (name.startsWith("desktop_")) return "Using the computer";
			return `Using ${name}`;
	}
}
