//! Where a window keeps the update it downloaded (TD-5510).
//!
//! On Linux the single-instance check covers one desktop session, so a
//! second session (a remote desktop, say) opens a second window on the same
//! data folder. Both check for updates on the same clock. When they shared
//! one folder, each wiped it before its own download and both wrote the
//! same `.partial`: one failed its checksum and deleted the file, and the
//! other found nothing to read back. So each window has its own folder,
//! named after its process, and removes only what nobody can still need.

use std::path::{Path, PathBuf};

const PREFIX: &str = "stage-";
/// Holds the process id of the installer that copies out of this folder
/// after its window has quit.
const INSTALLER: &str = "installer.pid";

pub fn dir(data_dir: &Path, window: u32) -> PathBuf {
    data_dir.join("updates").join(format!("{PREFIX}{window}"))
}

/// An empty folder for *window*'s next download.
pub fn reset(data_dir: &Path, window: u32) -> PathBuf {
    let stage = dir(data_dir, window);
    let _ = std::fs::remove_dir_all(&stage);
    let _ = std::fs::create_dir_all(&stage);
    stage
}

pub fn note_installer(stage: &Path, pid: u32) {
    let _ = std::fs::write(stage.join(INSTALLER), pid.to_string());
}

/// Before *window* has downloaded anything: its own folder can only be from
/// an earlier process with the same number, and `stage/` is the one every
/// window shared up to 0.5.18.
pub fn clear_at_launch(data_dir: &Path, window: u32, alive: impl Fn(u32) -> bool) {
    let _ = std::fs::remove_dir_all(data_dir.join("updates").join("stage"));
    let _ = std::fs::remove_dir_all(dir(data_dir, window));
    sweep(data_dir, alive);
}

/// Remove the folders whose window has quit and whose installer is done.
pub fn sweep(data_dir: &Path, alive: impl Fn(u32) -> bool) {
    let Ok(entries) = std::fs::read_dir(data_dir.join("updates")) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(window) = name
            .to_str()
            .and_then(|n| n.strip_prefix(PREFIX))
            .and_then(|n| n.parse::<u32>().ok())
        else {
            continue;
        };
        let installer = std::fs::read_to_string(entry.path().join(INSTALLER))
            .ok()
            .and_then(|text| text.trim().parse::<u32>().ok());
        if !alive(window) && !installer.is_some_and(&alive) {
            let _ = std::fs::remove_dir_all(entry.path());
        }
    }
}
