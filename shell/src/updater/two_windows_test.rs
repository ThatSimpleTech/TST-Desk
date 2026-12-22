//! Two windows on one data folder, both updating (TD-5510).

use std::path::{Path, PathBuf};

use super::apply::install_source;
use super::stage;

const FIRST: u32 = 101;
const SECOND: u32 = 202;
const INSTALLER: u32 = 303;

fn data_dir(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("tst-5510-{name}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

/// A finished download in *window*'s stage.
fn download(data_dir: &Path, window: u32) -> PathBuf {
    let payload = stage::reset(data_dir, window).join("TST-Desk.AppImage");
    std::fs::write(&payload, window.to_string()).unwrap();
    payload
}

#[test]
fn a_second_download_leaves_the_first_one_alone() {
    let data = data_dir("download");
    let first = download(&data, FIRST);
    let second = download(&data, SECOND);
    assert_ne!(first, second);
    assert_eq!(std::fs::read_to_string(&first).unwrap(), "101");
    assert_eq!(std::fs::read_to_string(&second).unwrap(), "202");
    let _ = std::fs::remove_dir_all(&data);
}

#[test]
fn a_window_that_starts_keeps_the_download_of_one_that_is_open() {
    let data = data_dir("launch");
    let open = download(&data, FIRST);
    stage::clear_at_launch(&data, SECOND, |pid| pid == FIRST || pid == SECOND);
    assert!(open.is_file());
    let _ = std::fs::remove_dir_all(&data);
}

#[test]
fn a_closed_windows_download_is_removed_once_its_installer_is_done() {
    let data = data_dir("sweep");
    let payload = download(&data, FIRST);
    stage::note_installer(payload.parent().unwrap(), INSTALLER);
    // The window has quit and its installer is still copying from here.
    stage::sweep(&data, |pid| pid == INSTALLER);
    assert!(payload.is_file());
    stage::sweep(&data, |_| false);
    assert!(!payload.parent().unwrap().exists());
    let _ = std::fs::remove_dir_all(&data);
}

#[test]
fn a_launch_clears_what_earlier_versions_and_an_earlier_process_left() {
    let data = data_dir("leftovers");
    // Every window shared `stage/` before TD-5510.
    let shared = data.join("updates").join("stage");
    std::fs::create_dir_all(&shared).unwrap();
    std::fs::write(shared.join("TST-Desk.AppImage.partial"), b"half").unwrap();
    // The system gave this window the number an earlier one had.
    let reused = download(&data, SECOND);
    let closed = download(&data, FIRST);
    std::fs::write(data.join("updates").join("apply.log"), b"kept").unwrap();
    stage::clear_at_launch(&data, SECOND, |pid| pid == SECOND);
    assert!(!shared.exists());
    assert!(!reused.exists());
    assert!(!closed.exists());
    assert!(data.join("updates").join("apply.log").is_file());
    let _ = std::fs::remove_dir_all(&data);
}

/// The window starts its installer and quits while another one looks.
#[test]
fn a_window_that_quits_during_the_sweep_keeps_its_installers_download() {
    let data = data_dir("quitting");
    let payload = download(&data, FIRST);
    stage::sweep(&data, |pid| {
        if pid == FIRST {
            stage::note_installer(payload.parent().unwrap(), INSTALLER);
        }
        pid == INSTALLER
    });
    assert!(payload.is_file());
    let _ = std::fs::remove_dir_all(&data);
}

/// One window downloaded 0.5.19. Another then installed and opened 0.5.20.
#[test]
fn an_older_download_does_not_replace_a_newer_app() {
    let data = data_dir("older");
    let (app, copy) = (Path::new("/apps/TST Desk"), Path::new("/other/TST Desk"));
    let download = Path::new("/download");
    let source = |version: &str| {
        let opened = stage::opened_version(&data, app);
        install_source(version, download, Some(app), opened.as_deref())
    };
    assert_eq!(source("0.5.19"), download);
    stage::note_opened(&data, app, "0.5.18");
    assert_eq!(source("0.5.19"), download);
    stage::note_opened(&data, app, "0.5.20");
    assert_eq!(source("0.5.19"), app);
    assert_eq!(source("0.5.20"), download);
    assert_eq!(source("0.5.21"), download);
    // A copy of the app somewhere else says nothing about this one.
    stage::note_opened(&data, copy, "0.5.20");
    assert_eq!(source("0.5.19"), download);
    let _ = std::fs::remove_dir_all(&data);
}

/// bash reads a script while it runs, so each window has its own.
#[cfg(target_os = "linux")]
#[test]
fn a_windows_installer_runs_from_its_own_folder() {
    let data = data_dir("script");
    let payload = download(&data, FIRST);
    let stage = payload.parent().unwrap();
    let dest = data.join("app");
    let pid = super::apply::spawn_helper(
        super::plan::PackageKind::AppImage,
        &data.join("updates"),
        stage,
        &payload,
        Some(&dest),
    )
    .unwrap();
    // It waits for this process to quit, so it is still running.
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(20);
    let mut command = Vec::new();
    while command.is_empty() && std::time::Instant::now() < deadline {
        // Empty for an instant while the process starts.
        command = std::fs::read(format!("/proc/{pid}/cmdline")).unwrap();
    }
    crate::daemon::kill_spawned_group(pid);
    let script = stage.join("apply-appimage.sh");
    assert!(script.is_file());
    let command = String::from_utf8_lossy(&command);
    assert!(command.contains(&*script.to_string_lossy()), "{command:?}");
    assert!(!dest.exists());
    let _ = std::fs::remove_dir_all(&data);
}

/// Both windows were told to restart. The second installer runs start to
/// finish while the first is still copying.
#[cfg(target_os = "linux")]
#[test]
fn two_installers_at_once_both_finish_with_a_whole_app() {
    use std::io::Write;
    use std::process::{Command, Stdio};

    let dir = data_dir("installers");
    let opened = dir.join("opened");
    let app = |tag: &str| {
        let note = format!("echo {tag} >> '{}'", opened.display());
        format!("#!/bin/sh\n{note}\nexit 0\n# {}\n", "x".repeat(4000))
    };
    let dest = dir.join("TST-Desk.AppImage");
    std::fs::write(&dest, app("old")).unwrap();
    let slow = dir.join("slow-download");
    assert!(Command::new("mkfifo")
        .arg(&slow)
        .status()
        .unwrap()
        .success());
    let quick = dir.join("quick-download");
    std::fs::write(&quick, app("quick")).unwrap();
    let script = dir.join("helper.sh");
    std::fs::write(&script, super::apply::APPIMAGE_HELPER).unwrap();
    // A window that has already quit: a child that has been waited for.
    let gone = || {
        let mut child = Command::new("true").spawn().unwrap();
        let pid = child.id();
        child.wait().unwrap();
        pid.to_string()
    };
    // An installer that was killed while it copied, and a file of someone else's.
    let left = dir.join(format!("TST-Desk.AppImage.tst-new.{}", gone()));
    let other = dir.join("TST-Desk.AppImage.tst-new.txt");
    std::fs::write(&left, "").unwrap();
    std::fs::write(&other, "").unwrap();
    // The same window twice: its button was clicked again before it quit.
    let window = gone();
    let install = |src: &Path| {
        let mut cmd = Command::new("/bin/bash");
        cmd.arg(&script).arg(&window).arg(src).arg(&dest);
        cmd.stdin(Stdio::null()).stdout(Stdio::null());
        cmd
    };

    let whole = app("slow");
    let (start, rest) = whole.as_bytes().split_at(2000);
    // Read and write, so opening does not wait for the installer.
    let mut feed = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(&slow)
        .unwrap();
    feed.write_all(start).unwrap();
    let mut first = install(&slow).spawn().unwrap();
    let copying = || {
        std::fs::read_dir(&dir).unwrap().flatten().any(|entry| {
            entry.file_name().to_string_lossy().contains(".tst-new")
                && entry.metadata().is_ok_and(|m| m.len() > 0)
        })
    };
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(20);
    while !copying() {
        assert!(
            std::time::Instant::now() < deadline,
            "the first never copied"
        );
        std::thread::sleep(std::time::Duration::from_millis(20));
    }

    assert!(install(&quick).status().unwrap().success());
    assert_eq!(std::fs::read_to_string(&dest).unwrap(), app("quick"));
    feed.write_all(rest).unwrap();
    drop(feed);
    assert!(first.wait().unwrap().success());
    assert_eq!(std::fs::read_to_string(&dest).unwrap(), whole);
    assert!(!copying(), "a temporary copy was left behind");
    assert!(!left.exists());
    assert!(other.exists());
    let both = || {
        let text = std::fs::read_to_string(&opened).unwrap_or_default();
        text.contains("quick") && text.contains("slow")
    };
    while !both() {
        assert!(std::time::Instant::now() < deadline, "one did not reopen");
        std::thread::sleep(std::time::Duration::from_millis(20));
    }
    let _ = std::fs::remove_dir_all(&dir);
}
