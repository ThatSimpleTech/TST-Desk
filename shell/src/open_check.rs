//! What the window may hand to the OS opener (PKG-12, INSPECT-03).
//!
//! Every "open in the system editor" control goes through the host's
//! `open_path` command. The opener plugin's `allow-open-path` permission was
//! granted with no scope, which allows nothing, so every one of them did
//! nothing in a release build. Rather than a static glob scope (the paths sit
//! in whichever workspace the person picked), the host checks each path when
//! it is asked: it must exist, and it must not be something the OS opener
//! would run instead of show.
//!
//! What "open" does with a file depends on the system. Windows runs a `.bat`
//! or `.js`, so a click on a name in the chat could run what an agent had
//! written (TD-5583). [`open`] shows such a file in the text editor there, or
//! in its folder when it is not text.

use std::path::{Path, PathBuf};

use tauri::AppHandle;
use tauri_plugin_opener::OpenerExt;

/// Binary installers and OS launchers that should not be launched blindly.
/// Source code and scripts (`.js`, `.sh`, `.py`, `.ps1`, etc.) open normally in
/// the user's editor.
const RUNNABLE: &[&str] = &[
    "desktop", "app", "appimage", "bin", "exe", "com", "msi", "msp", "scr", "lnk", "url", "deb",
    "rpm", "pkg", "dmg", "apk", "reg",
];

/// Text that Windows runs when it is opened: by itself, or once the program
/// for it is installed (Python, Git, Perl, Ruby, PHP, Tcl, AutoHotkey).
const WINDOWS_RUNS_TEXT: &[&str] = &[
    "bat", "cmd", "vbs", "vbe", "js", "jse", "mjs", "cjs", "wsf", "wsh", "ws", "hta", "sct", "py",
    "pyw", "sh", "bash", "zsh", "pl", "rb", "rbw", "php", "tcl", "ahk",
];
/// Java runs these on every system where it is installed (TD-5605).
const JAVA_RUNS: &[&str] = &["jar", "jnlp"];
/// The same as the text Windows runs, for files that no text editor shows.
const WINDOWS_RUNS_OTHER: &[&str] = &[
    "pif",
    "cpl",
    "msc",
    "chm",
    "scf",
    "gadget",
    "application",
    "appref-ms",
    "settingcontent-ms",
    "diagcab",
    "pyz",
    "pyzw",
    "pyc",
    "pyo",
    "xll",
    "msix",
    "appx",
    "msixbundle",
    "appxbundle",
    "appinstaller",
];
/// Terminal runs these on macOS.
const MACOS_RUNS_TEXT: &[&str] = &["command", "tool", "terminal"];
/// Folders that macOS starts as programs.
const MACOS_PROGRAMS: &[&str] = &["app", "workflow", "action", "prefpane"];

/// How a file is shown to the person who clicked on its name.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Show {
    /// With the program the system has for it.
    Program,
    TextEditor,
    InFolder,
}

/// `os` is `std::env::consts::OS`, so that every system can be tested on one.
fn show_on(os: &str, path: &Path, is_dir: bool) -> Show {
    // Windows drops spaces and dots at the end of a name.
    let name = path
        .file_name()
        .map(|n| n.to_string_lossy().to_lowercase())
        .unwrap_or_default();
    let ext = name
        .trim_end_matches([' ', '.'])
        .rsplit_once('.')
        .map(|(_, ext)| ext)
        .unwrap_or_default();
    match os {
        _ if !is_dir && JAVA_RUNS.contains(&ext) => Show::InFolder,
        "windows" if !is_dir && WINDOWS_RUNS_TEXT.contains(&ext) => Show::TextEditor,
        "windows" if !is_dir && WINDOWS_RUNS_OTHER.contains(&ext) => Show::InFolder,
        "macos" if !is_dir && MACOS_RUNS_TEXT.contains(&ext) => Show::TextEditor,
        "macos" if is_dir && MACOS_PROGRAMS.contains(&ext) => Show::InFolder,
        _ => Show::Program,
    }
}

/// Show a checked file or folder; never run it.
pub(crate) fn open(app: &AppHandle, path: &Path) -> Result<(), String> {
    let opener = app.opener();
    let text = path.to_string_lossy();
    let os = std::env::consts::OS;
    match show_on(os, path, path.is_dir()) {
        Show::Program => opener.open_path(text, None::<&str>),
        Show::TextEditor => {
            let (file, editor) = text_editor(os, &text);
            opener.open_path(file, Some(editor))
        }
        Show::InFolder => opener.reveal_item_in_dir(path),
    }
    .map_err(|e| e.to_string())
}

/// The file and the editor that is always there. By its full path on
/// Windows, and the file in quotes: it becomes a command line, and a file
/// name there cannot hold a quote.
fn text_editor(os: &str, file: &str) -> (String, String) {
    if os != "windows" {
        return (file.to_string(), "TextEdit".into());
    }
    let root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into());
    let editor = format!(r"{root}\System32\notepad.exe");
    (format!("\"{file}\""), editor)
}

/// The canonical path to open, or why it is refused (a sentence for a toast).
pub fn openable(path: &str) -> Result<PathBuf, String> {
    let raw = Path::new(path.trim());
    if raw.as_os_str().is_empty() {
        return Err("No file was named.".into());
    }
    let real = raw
        .canonicalize()
        .map_err(|_| format!("{} is not there any more.", raw.display()))?;
    if real.is_dir() {
        return Ok(real);
    }
    let name = real
        .file_name()
        .map(|n| n.to_string_lossy().to_lowercase())
        .unwrap_or_default();
    let runnable_ext = real
        .extension()
        .map(|e| e.to_string_lossy().to_lowercase())
        .is_some_and(|e| RUNNABLE.contains(&e.as_str()));
    if runnable_ext || native_binary(&real) {
        return Err(format!(
            "{name} is a program or launcher, so it is not opened from here. Open its folder instead."
        ));
    }
    Ok(real)
}

/// True only for compiled native executables (ELF, Mach-O, or PE magic bytes).
/// Plain text scripts with `+x` (or files on exFAT/NTFS/WSL mounts where every
/// file carries `0755`) open normally in the user's editor.
fn native_binary(path: &Path) -> bool {
    use std::io::Read;
    let Ok(mut file) = std::fs::File::open(path) else {
        return false;
    };
    let mut magic = [0u8; 4];
    let Ok(n) = file.read(&mut magic) else {
        return false;
    };
    if n < 4 {
        return false;
    }
    matches!(
        magic,
        [0x7f, b'E', b'L', b'F'] // ELF
            | [0xfe, 0xed, 0xfa, 0xce] // Mach-O 32-bit BE
            | [0xce, 0xfa, 0xed, 0xfe] // Mach-O 32-bit LE
            | [0xfe, 0xed, 0xfa, 0xcf] // Mach-O 64-bit BE
            | [0xcf, 0xfa, 0xed, 0xfe] // Mach-O 64-bit LE
            | [0xca, 0xfe, 0xba, 0xbe] // Mach-O fat binary
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn scratch(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("tst-open-check-{}-{name}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn a_document_script_and_folder_open() {
        let dir = scratch("docs");
        for name in ["AGENTS.md", "index.js", "setup.sh", "script.py", "run.ps1"] {
            let file = dir.join(name);
            fs::write(&file, "# text\n").unwrap();
            assert_eq!(
                openable(file.to_str().unwrap()).unwrap(),
                file.canonicalize().unwrap(),
                "{name}"
            );
        }
        assert!(openable(dir.to_str().unwrap()).is_ok());
    }

    /// m-click-runs: an agent writes `build.bat`, the person clicks on its
    /// name, and Windows runs it.
    #[test]
    fn a_click_never_runs_a_file() {
        let show = |os: &str, name: &str| show_on(os, Path::new(name), false);
        for name in [
            "a.bat", "a.CMD", "a.vbs", "index.js", "a.wsf", "a.hta", "a.py", "a.sh",
        ] {
            assert_eq!(show("windows", name), Show::TextEditor, "{name}");
        }
        // Windows opens these as `a.bat` too.
        assert_eq!(show("windows", "a.bat. ."), Show::TextEditor);
        for name in ["a.jar", "a.pif", "a.msc", "a.chm", "a.pyz"] {
            assert_eq!(show("windows", name), Show::InFolder, "{name}");
        }
        for name in ["a.md", "run.ps1", "a.html", "a.ts", "bat", "notes"] {
            assert_eq!(show("windows", name), Show::Program, "{name}");
        }
        assert_eq!(show("macos", "a.command"), Show::TextEditor);
        for os in ["linux", "macos"] {
            assert_eq!(show(os, "build/Tool.JAR"), Show::InFolder, "{os}");
            assert_eq!(show(os, "a.jnlp"), Show::InFolder, "{os}");
        }
        // An editor is the program for these on the other systems.
        for name in ["index.js", "a.py", "a.sh", "a.bat"] {
            assert_eq!(show("linux", name), Show::Program, "{name}");
            assert_eq!(show("macos", name), Show::Program, "{name}");
        }
    }

    #[test]
    fn notepad_gets_a_path_with_spaces_as_one() {
        let (file, editor) = text_editor("windows", r"C:\my work\a.bat");
        assert_eq!(file, r#""C:\my work\a.bat""#);
        assert!(editor.ends_with(r"\System32\notepad.exe"), "{editor}");
        let mac = text_editor("macos", "/w/a b.command");
        assert_eq!(mac, ("/w/a b.command".into(), "TextEdit".into()));
    }

    #[test]
    fn a_folder_that_is_a_program_is_shown_not_started() {
        let show = |os: &str, name: &str| show_on(os, Path::new(name), true);
        assert_eq!(show("macos", "/w/Tool.app"), Show::InFolder);
        assert_eq!(show("macos", "/w/src"), Show::Program);
        assert_eq!(show("windows", r"next.js"), Show::Program);
        assert_eq!(show("linux", "/w/Tool.app"), Show::Program);
    }

    #[test]
    fn a_missing_path_is_refused_with_a_sentence() {
        let err = openable("/nonexistent/tst/nowhere.md").unwrap_err();
        assert!(err.contains("is not there any more"), "{err}");
        assert!(openable("  ").is_err());
    }

    #[test]
    fn binary_installers_and_launchers_are_refused() {
        let dir = scratch("run");
        for name in [
            "evil.desktop",
            "Install.EXE",
            "pkg.msi",
            "x.appimage",
            "app.dmg",
        ] {
            let file = dir.join(name);
            fs::write(&file, "x").unwrap();
            let err = openable(file.to_str().unwrap()).unwrap_err();
            assert!(err.contains("program or launcher"), "{name}: {err}");
        }
    }

    #[cfg(unix)]
    #[test]
    fn executable_text_script_opens_while_elf_binary_is_refused() {
        use std::os::unix::fs::PermissionsExt;
        let dir = scratch("exec");
        let script = dir.join("notes.sh");
        fs::write(&script, "#!/bin/sh\necho hi\n").unwrap();
        fs::set_permissions(&script, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(openable(script.to_str().unwrap()).is_ok());

        let elf = dir.join("compiled_bin");
        fs::write(&elf, b"\x7fELF\x02\x01\x01\x00").unwrap();
        fs::set_permissions(&elf, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(openable(elf.to_str().unwrap()).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn a_link_is_judged_by_what_it_points_to() {
        let dir = scratch("link");
        let target = dir.join("launch.desktop");
        fs::write(&target, "[Desktop Entry]\n").unwrap();
        let link = dir.join("readme.md");
        std::os::unix::fs::symlink(&target, &link).unwrap();
        assert!(openable(link.to_str().unwrap()).is_err());
    }
}
