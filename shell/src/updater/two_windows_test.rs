//! Two windows on one data folder, both updating (TD-5510).

use std::path::{Path, PathBuf};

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
    std::fs::write(data.join("updates").join("apply.log"), b"kept").unwrap();
    stage::clear_at_launch(&data, SECOND, |pid| pid == SECOND);
    assert!(!shared.exists());
    assert!(!reused.exists());
    assert!(data.join("updates").join("apply.log").is_file());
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
    let app = |tag: &str| format!("#!/bin/sh\nexit 0\n# {tag} {}\n", "x".repeat(4000));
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
    let install = |src: &Path| {
        let mut cmd = Command::new("/bin/bash");
        cmd.arg(&script).arg(gone()).arg(src).arg(&dest);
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
    let _ = std::fs::remove_dir_all(&dir);
}
