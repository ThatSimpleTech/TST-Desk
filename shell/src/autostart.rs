//! Start with the computer (TD-5603), without a window ([`background`]).
//!
//! Each system has its own list, and the person can change it there too, so
//! that list decides whether it is on. `autostart.yaml` in the data folder
//! says that the person was asked. No administrator is needed.
//!
//! | System | Entry |
//! |-|-|
//! | Linux | `~/.config/autostart/com.thatsimpletech.tstdesk.desktop` |
//! | macOS | `~/Library/LaunchAgents/com.thatsimpletech.tstdesk.plist` |
//! | Windows | `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` |
//!
//! [`background`]: crate::background

use std::path::{Path, PathBuf};

use serde::Serialize;
use tauri::Emitter;

use crate::background::ARGUMENT;

#[cfg_attr(windows, allow(dead_code))]
const ID: &str = "com.thatsimpletech.tstdesk";

/// What the system has for this app.
#[derive(Clone, Debug, PartialEq, Eq)]
enum Entry {
    Missing,
    /// Switched off in the system's own settings.
    Off,
    /// As it is written there.
    On(String),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub struct Autostart {
    /// False for a build from the source, whose place is not where it stays.
    available: bool,
    asked: bool,
    enabled: bool,
}

/// Off the main thread: Windows is asked with a program.
#[tauri::command(async)]
pub fn autostart_state() -> Autostart {
    state(&crate::daemon::data_dir())
}

/// Tells every window, so that the question goes from all of them.
#[tauri::command(async)]
pub fn set_autostart(app: tauri::AppHandle, enabled: bool) -> Result<Autostart, String> {
    let state = set(enabled)?;
    let _ = app.emit("autostart-state", state);
    Ok(state)
}

fn set(enabled: bool) -> Result<Autostart, String> {
    let data_dir = crate::daemon::data_dir();
    if enabled {
        system::write(&entry_text(&program()?))?;
    } else {
        system::remove()?;
    }
    log::info!("start with the computer: {enabled}");
    std::fs::write(answer_file(&data_dir), format!("enabled: {enabled}\n"))
        .map_err(|e| format!("The answer could not be saved: {e}"))?;
    Ok(state(&data_dir))
}

/// At each start: the app may have been moved, or renamed with its version.
pub(crate) fn refresh() {
    let Ok(program) = program() else { return };
    let Some(text) = refreshed(&system::read(), &program.to_string_lossy()) else {
        return;
    };
    match system::write(&text) {
        Ok(()) => log::info!("start with the computer: the entry names this app again"),
        Err(e) => log::warn!("start with the computer: {e}"),
    }
}

/// The entry with *program* in it, when it names another place. Only that is
/// changed: an entry that the person removed or switched off stays so, and so
/// does whatever else they wrote into it, a delay for instance.
fn refreshed(entry: &Entry, program: &str) -> Option<String> {
    let Entry::On(old) = entry else { return None };
    let new = if cfg!(target_os = "macos") {
        moved_launch_agent(old, program)
    } else if cfg!(windows) {
        moved_run_value(old, program)
    } else {
        moved_desktop_entry(old, program)
    };
    (new != *old).then_some(new)
}

fn state(data_dir: &Path) -> Autostart {
    Autostart {
        available: program().is_ok(),
        asked: answer_file(data_dir).is_file(),
        enabled: matches!(system::read(), Entry::On(_)),
    }
}

fn answer_file(data_dir: &Path) -> PathBuf {
    data_dir.join("autostart.yaml")
}

/// What the system is to start.
fn program() -> Result<PathBuf, String> {
    let exe = std::env::current_exe().map_err(|e| format!("This app was not found: {e}"))?;
    if crate::updater::looks_like_dev_build(&exe) {
        return Err("A build from the source does not start with the computer.".into());
    }
    if exe
        .components()
        .any(|c| c.as_os_str() == "AppTranslocation")
    {
        // macOS runs a downloaded app from a place that changes each time.
        return Err("Move TST Desk to the Applications folder first.".into());
    }
    // An AppImage's program lies in a folder that is gone when it ends.
    let image = std::env::var_os("APPIMAGE").map(PathBuf::from);
    Ok(image.filter(|image| image.is_file()).unwrap_or(exe))
}

fn entry_text(program: &Path) -> String {
    let program = program.to_string_lossy();
    if cfg!(target_os = "macos") {
        launch_agent(&program)
    } else if cfg!(windows) {
        run_value(&program)
    } else {
        desktop_entry(&program)
    }
}

/// The file's own rule: a backslash is written twice.
fn in_a_desktop_entry(text: &str) -> String {
    text.replace('\\', r"\\")
}

/// `Exec` has a second layer: a quoted word, in which four signs get a
/// backslash.
fn exec_word(program: &str) -> String {
    let mut word = String::new();
    for sign in program.replace('%', "%%").chars() {
        if matches!(sign, '"' | '`' | '$' | '\\') {
            word.push('\\');
        }
        word.push(sign);
    }
    format!("\"{}\"", in_a_desktop_entry(&word))
}

fn desktop_entry(program: &str) -> String {
    format!(
        "[Desktop Entry]\nType=Application\nName=TST Desk\n\
         Comment=Start TST Desk without a window\n\
         Exec={} {ARGUMENT}\nTryExec={}\nIcon=tst-desk\nTerminal=false\n\
         StartupNotify=false\nX-GNOME-Autostart-enabled=true\n",
        exec_word(program),
        in_a_desktop_entry(program),
    )
}

/// `TryExec` says for which place the entry was written.
fn moved_desktop_entry(old: &str, program: &str) -> String {
    const TRY: &str = "TryExec=";
    let Some(before) = old.lines().find_map(|line| line.strip_prefix(TRY)) else {
        return old.into();
    };
    let word = exec_word(&before.replace(r"\\", r"\"));
    let lines = old.split_inclusive('\n').map(|line| {
        if let Some(tried) = line.strip_prefix(TRY) {
            let place = in_a_desktop_entry(program);
            format!("{TRY}{}", tried.replacen(before, &place, 1))
        } else if line.starts_with("Exec=") {
            line.replacen(&word, &exec_word(program), 1)
        } else {
            line.into()
        }
    });
    lines.collect()
}

/// A desktop's settings switch an entry off with one of these lines.
#[cfg_attr(any(windows, target_os = "macos"), allow(dead_code))]
fn desktop_entry_is_on(text: &str) -> bool {
    !text.lines().any(|line| {
        let line = line.replace(' ', "").to_lowercase();
        line == "hidden=true" || line == "x-gnome-autostart-enabled=false"
    })
}

fn in_a_launch_agent(program: &str) -> String {
    program
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

fn launch_agent(program: &str) -> String {
    let program = in_a_launch_agent(program);
    format!(
        r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>{ID}</string>
	<key>ProgramArguments</key>
	<array>
		<string>{program}</string>
		<string>{ARGUMENT}</string>
	</array>
	<key>RunAtLoad</key>
	<true/>
	<key>ProcessType</key>
	<string>Interactive</string>
</dict>
</plist>
"#
    )
}

fn run_value(program: &str) -> String {
    format!("\"{program}\" {ARGUMENT}")
}

/// The first argument, when it is this app in some place: the person may have
/// put another program before it.
fn moved_launch_agent(old: &str, program: &str) -> String {
    let first = || {
        let list = old.find("<key>ProgramArguments</key>")?;
        between(old, list, "<string>", "</string>")
    };
    moved(old, first(), '/', &in_a_launch_agent(program))
}

fn moved_run_value(old: &str, program: &str) -> String {
    moved(old, between(old, 0, "\"", "\""), '\\', program)
}

/// Where in *text* the first word between *open* and *close* stands.
fn between(text: &str, from: usize, open: &str, close: &str) -> Option<std::ops::Range<usize>> {
    let start = from + text[from..].find(open)? + open.len();
    let end = start + text[start..].find(close)?;
    Some(start..end)
}

/// *text* with *program* at *place*, if the same file is named there.
fn moved(text: &str, place: Option<std::ops::Range<usize>>, slash: char, program: &str) -> String {
    let name = |path: &str| path.rsplit(slash).next().map(String::from);
    match place {
        Some(place) if name(&text[place.clone()]) == name(program) => {
            format!("{}{program}{}", &text[..place.start], &text[place.end..])
        }
        _ => text.into(),
    }
}

/// The data in what `reg query <key> /v <name>` prints.
#[cfg_attr(not(windows), allow(dead_code))]
fn registry_data<'a>(printed: &'a str, kind: &str) -> Option<&'a str> {
    let (_, data) = printed.split_once(kind)?;
    data.lines().next().map(str::trim)
}

/// The task manager keeps its own list; an odd first byte is "disabled".
#[cfg_attr(not(windows), allow(dead_code))]
fn switched_off_in_the_task_manager(data: &str) -> bool {
    let first = data.get(..2).and_then(|b| u8::from_str_radix(b, 16).ok());
    first.is_some_and(|byte| byte % 2 == 1)
}

/// Linux and macOS: a file in a folder that the system reads at login.
#[cfg(not(windows))]
mod system {
    use super::Entry;
    use std::path::PathBuf;

    #[cfg(target_os = "macos")]
    fn file() -> Option<PathBuf> {
        let name = format!("{}.plist", super::ID);
        dirs::home_dir().map(|home| home.join("Library/LaunchAgents").join(name))
    }

    #[cfg(not(target_os = "macos"))]
    fn file() -> Option<PathBuf> {
        let name = format!("{}.desktop", super::ID);
        dirs::config_dir().map(|config| config.join("autostart").join(name))
    }

    pub(super) fn read() -> Entry {
        match file().and_then(|file| std::fs::read_to_string(file).ok()) {
            None => Entry::Missing,
            Some(text) if cfg!(target_os = "macos") || super::desktop_entry_is_on(&text) => {
                Entry::On(text)
            }
            Some(_) => Entry::Off,
        }
    }

    pub(super) fn write(text: &str) -> Result<(), String> {
        let file = file().ok_or("There is no home folder.")?;
        let folder = file.parent().unwrap_or(&file);
        std::fs::create_dir_all(folder)
            .and_then(|()| std::fs::write(&file, text))
            .map_err(|e| format!("{} could not be written: {e}", file.display()))
    }

    pub(super) fn remove() -> Result<(), String> {
        let file = file().ok_or("There is no home folder.")?;
        match std::fs::remove_file(&file) {
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => {
                Err(format!("{} could not be removed: {e}", file.display()))
            }
            _ => Ok(()),
        }
    }
}

#[cfg(windows)]
mod system {
    use super::{registry_data, switched_off_in_the_task_manager, Entry};

    const RUN: &str = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run";
    const APPROVED: &str =
        r"HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run";
    const NAME: &str = "TST Desk";

    fn reg(args: &[&str]) -> Result<String, String> {
        use std::os::windows::process::CommandExt;
        const NO_WINDOW: u32 = 0x0800_0000;
        let ran = std::process::Command::new("reg")
            .args(args)
            .creation_flags(NO_WINDOW)
            .output()
            .map_err(|e| format!("The registry could not be opened: {e}"))?;
        if ran.status.success() {
            Ok(String::from_utf8_lossy(&ran.stdout).into_owned())
        } else {
            Err(String::from_utf8_lossy(&ran.stderr).trim().to_string())
        }
    }

    pub(super) fn read() -> Entry {
        let Ok(printed) = reg(&["query", RUN, "/v", NAME]) else {
            return Entry::Missing;
        };
        let approved = reg(&["query", APPROVED, "/v", NAME]).unwrap_or_default();
        if registry_data(&approved, "REG_BINARY").is_some_and(switched_off_in_the_task_manager) {
            return Entry::Off;
        }
        registry_data(&printed, "REG_SZ").map_or(Entry::Missing, |data| Entry::On(data.into()))
    }

    pub(super) fn write(text: &str) -> Result<(), String> {
        reg(&["add", RUN, "/v", NAME, "/t", "REG_SZ", "/d", text, "/f"])?;
        // Without this a "disabled" of the task manager would still hold.
        let _ = reg(&["delete", APPROVED, "/v", NAME, "/f"]);
        Ok(())
    }

    pub(super) fn remove() -> Result<(), String> {
        if read() == Entry::Missing {
            return Ok(());
        }
        reg(&["delete", RUN, "/v", NAME, "/f"]).map(|_| ())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_desktop_entry_starts_any_path() {
        let text = desktop_entry(r#"/home/a b/100% "$x"\TST.AppImage"#);
        let exec = text.lines().find(|l| l.starts_with("Exec=")).unwrap();
        assert_eq!(
            exec,
            r#"Exec="/home/a b/100%% \\"\\$x\\"\\\\TST.AppImage" --background"#
        );
        let tries = text.lines().find(|l| l.starts_with("TryExec=")).unwrap();
        assert_eq!(tries, r#"TryExec=/home/a b/100% "$x"\\TST.AppImage"#);
    }

    /// Each start wrote the whole entry anew.
    #[test]
    fn what_the_person_wrote_into_a_desktop_entry_stays() {
        let old = r#"/home/a b/50% "$x"\TST-0.5.20.AppImage"#;
        let new = r#"/home/a b/50% "$x"\TST-0.5.21.AppImage"#;
        let delay = "X-GNOME-Autostart-Delay=60\n";
        let theirs = |program| {
            let text = desktop_entry(program) + delay;
            text.replace(" --background\n", " --background --other\n")
        };
        assert_eq!(moved_desktop_entry(&theirs(old), old), theirs(old));
        assert_eq!(moved_desktop_entry(&theirs(old), new), theirs(new));
        // Their own command is not this app's to change.
        let own = theirs(old).replace("Exec=\"", "Exec=sh -c \"sleep 9; ");
        let kept = moved_desktop_entry(&own, new);
        assert!(kept.contains("Exec=sh -c \"sleep 9; "), "{kept}");
        assert_eq!(
            moved_desktop_entry("[Desktop Entry]\n", new),
            "[Desktop Entry]\n"
        );
    }

    #[test]
    fn what_the_person_wrote_into_a_launch_agent_or_the_registry_stays() {
        let app = |folder: &str| format!("{folder}/TST Desk.app/Contents/MacOS/tst-desk");
        let (old, new) = (app("/Users/a/Down & up"), app("/Applications"));
        let theirs = |program| {
            let pause = "<key>ThrottleInterval</key>\n\t<integer>60</integer>\n</dict>";
            launch_agent(program).replace("</dict>", pause)
        };
        assert_eq!(moved_launch_agent(&theirs(&old), &old), theirs(&old));
        assert_eq!(moved_launch_agent(&theirs(&old), &new), theirs(&new));
        let array = "<array>\n\t\t<string>/bin/sh</string>";
        let own = theirs(&old).replace("<array>", array);
        assert_eq!(moved_launch_agent(&own, &new), own);

        let exe = |folder: &str| format!(r"{folder}\TST Desk\tst-desk.exe");
        let (old, new) = (exe(r"C:\Old"), exe(r"C:\Program Files"));
        let theirs = |program| run_value(program) + " --other";
        assert_eq!(moved_run_value(&theirs(&old), &old), theirs(&old));
        assert_eq!(moved_run_value(&theirs(&old), &new), theirs(&new));
        let own = r#""C:\Windows\cmd.exe" /c start"#;
        assert_eq!(moved_run_value(own, &new), own);
    }

    #[test]
    fn an_entry_that_is_not_there_or_is_off_is_not_written_again() {
        let (old, new) = ("/opt/old/tst-desk", "/opt/new/tst-desk");
        let on = |program| Entry::On(entry_text(Path::new(program)));
        assert_eq!(refreshed(&Entry::Missing, new), None);
        assert_eq!(refreshed(&Entry::Off, new), None);
        assert_eq!(refreshed(&on(new), new), None);
        // One that the person changed is not written anew either.
        let theirs = |program| entry_text(Path::new(program)) + "# theirs\n";
        assert_eq!(refreshed(&Entry::On(theirs(new)), new), None);
        #[cfg(not(windows))]
        assert_eq!(refreshed(&Entry::On(theirs(old)), new), Some(theirs(new)));
        #[cfg(windows)]
        let _ = old;
    }

    #[test]
    fn an_entry_switched_off_in_the_desktops_settings_is_off() {
        let text = desktop_entry("/usr/bin/tst-desk");
        assert!(desktop_entry_is_on(&text));
        assert!(!desktop_entry_is_on(&format!("{text}Hidden=true\n")));
        assert!(!desktop_entry_is_on(&text.replace(
            "X-GNOME-Autostart-enabled=true",
            "X-GNOME-Autostart-enabled = false"
        )));
    }

    #[test]
    fn a_launch_agent_starts_the_app_without_a_window() {
        let text = launch_agent("/Applications/A & B/TST Desk.app/Contents/MacOS/tst-desk");
        assert!(text.contains(
            "<string>/Applications/A &amp; B/TST Desk.app/Contents/MacOS/tst-desk</string>\n\
             \t\t<string>--background</string>"
        ));
        assert!(text.contains("<key>RunAtLoad</key>\n\t<true/>"));
    }

    #[test]
    fn the_registry_is_read_as_reg_prints_it() {
        let program = r"C:\Program Files\TST Desk\tst-desk.exe";
        let value = run_value(program);
        assert_eq!(
            value,
            r#""C:\Program Files\TST Desk\tst-desk.exe" --background"#
        );
        let key = r"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run";
        let printed = format!("\r\n{key}\r\n    TST Desk    REG_SZ    {value}\r\n\r\n");
        assert_eq!(registry_data(&printed, "REG_SZ"), Some(value.as_str()));
        assert!(switched_off_in_the_task_manager("0300000028A5D7E1B2C3D901"));
        assert!(!switched_off_in_the_task_manager(
            "020000000000000000000000"
        ));
        assert!(!switched_off_in_the_task_manager(""));
    }
}
