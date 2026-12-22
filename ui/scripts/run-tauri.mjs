/** Cross-platform tauri CLI wrapper — cmd.exe cannot parse `FOO=bar cmd`. */
import { spawn } from "node:child_process";
import { copyFileSync, existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const uiRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const bin = path.join(
	uiRoot,
	"node_modules",
	".bin",
	process.platform === "win32" ? "tauri.cmd" : "tauri",
);
const args = process.argv.slice(2);
// CI has no `tst-desk-dev` identity (TD-4903: v0.1 ships unsigned).
// Only Darwin: Windows cmd.exe mangles JSON if we pass --config via shell.
if (process.env.CI && process.platform === "darwin" && args[0] === "build") {
	args.push("--config", JSON.stringify({ bundle: { macOS: { signingIdentity: "-" } } }));
}
const env = { ...process.env, TAURI_APP_PATH: path.join(uiRoot, "..", "shell") };
// TD-5509: the AppImage carries its own GStreamer, which cannot load the
// plug-ins of a computer with a newer one, so without these the web view has
// no sound at all. bundleMediaFramework packs every plug-in installed here
// (86 MB unpacked on Ubuntu 22.04); these seven are what playing a reply needs.
const SOUND = ["app", "audioconvert", "audioresample", "autodetect", "coreelements", "pulseaudio", "volume"];
let soundDir = null;
if (process.platform === "linux" && args[0] === "build" && !env.GSTREAMER_PLUGINS_DIR) {
	const arch = process.arch === "arm64" ? "aarch64" : "x86_64";
	const from = [`/usr/lib/${arch}-linux-gnu`, "/usr/lib64", "/usr/lib"]
		.map((lib) => path.join(lib, "gstreamer-1.0"))
		.find((dir) => existsSync(dir));
	const files = SOUND.map((name) => `libgst${name}.so`);
	const missing = files.filter((file) => !from || !existsSync(path.join(from, file)));
	if (missing.length > 0) {
		console.error(
			`Missing GStreamer plug-ins: ${missing.join(", ")}. ` +
				"Install gstreamer1.0-plugins-base and gstreamer1.0-plugins-good.",
		);
		process.exit(1);
	}
	soundDir = mkdtempSync(path.join(tmpdir(), "tst-desk-gst-"));
	for (const file of files) copyFileSync(path.join(from, file), path.join(soundDir, file));
	env.GSTREAMER_PLUGINS_DIR = soundDir;
}
const child = spawn(bin, args, {
	cwd: uiRoot,
	env,
	stdio: "inherit",
	shell: process.platform === "win32",
});
child.on("exit", (code) => {
	if (soundDir) rmSync(soundDir, { recursive: true, force: true });
	process.exit(code ?? 1);
});
