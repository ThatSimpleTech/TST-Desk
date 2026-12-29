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

/// Each app file has its own record; a copy somewhere else is another app.
#[test]
fn the_version_that_opened_is_noted_for_that_app_file() {
    let data = data_dir("opened");
    let updates = data.join("updates");
    let (app, copy) = (data.join("TST Desk"), data.join("copy"));
    let link = data.join("link");
    std::fs::write(&app, "").unwrap();
    std::fs::write(&copy, "").unwrap();
    let noted = |app: &Path| std::fs::read_to_string(stage::opened_record(&updates, app)).ok();
    stage::note_opened(&data, &app, "0.5.20");
    stage::note_opened(&data, &copy, "0.5.18");
    assert_eq!(noted(&app).as_deref(), Some("0.5.20"));
    assert_eq!(noted(&copy).as_deref(), Some("0.5.18"));
    #[cfg(unix)]
    {
        std::os::unix::fs::symlink(&app, &link).unwrap();
        assert_eq!(noted(&link).as_deref(), Some("0.5.20"));
    }
    stage::clear_at_launch(&data, FIRST, |_| false);
    assert_eq!(noted(&app).as_deref(), Some("0.5.20"));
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
        "0.5.19",
        &data.join("updates"),
        stage,
        &payload,
        Some(&dest),
        None,
        &["--background"],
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
    assert!(command.ends_with("\0--background\0"), "{command:?}");
    assert!(!dest.exists());
    let _ = std::fs::remove_dir_all(&data);
}

/// Both windows were told to restart, and the second installer starts while
/// the first is still copying. The newer version stays, whoever has it.
#[cfg(target_os = "linux")]
#[test]
fn two_installers_at_once_leave_the_newer_app_whole() {
    use std::io::Write;
    use std::process::{Child, Command, Stdio};
    use std::time::{Duration, Instant};

    let wait_until = |what: &str, done: &dyn Fn() -> bool| {
        let deadline = Instant::now() + Duration::from_secs(20);
        while !done() {
            assert!(Instant::now() < deadline, "{what}");
            std::thread::sleep(Duration::from_millis(20));
        }
    };
    // A window that has already quit: a child that has been waited for.
    let gone = || {
        let mut child = Command::new("true").spawn().unwrap();
        let pid = child.id();
        child.wait().unwrap();
        pid.to_string()
    };
    for (first, second, stays) in [
        ("0.5.9", "0.5.10", "0.5.10"),
        ("0.5.10", "0.5.9", "0.5.10"),
        ("0.5.9", "0.5.9", "0.5.9"),
    ] {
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
        std::fs::write(&quick, app(second)).unwrap();
        let script = dir.join("helper.sh");
        std::fs::write(&script, super::apply::APPIMAGE_HELPER).unwrap();
        // An installer that was killed while it copied, and a file of someone else's.
        let left = dir.join(format!("TST-Desk.AppImage.tst-new.{}", gone()));
        let other = dir.join("TST-Desk.AppImage.tst-new.txt");
        std::fs::write(&left, "").unwrap();
        std::fs::write(&other, "").unwrap();
        // The same window twice: its button was clicked again before it quit.
        let window = gone();
        let install = |src: &Path, version: &str| -> Child {
            Command::new("/bin/bash")
                .arg(&script)
                .arg(&window)
                .arg(src)
                .arg(&dest)
                .arg(version)
                .arg(dir.join("record"))
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .spawn()
                .unwrap()
        };

        let whole = app(first);
        let (start, rest) = whole.as_bytes().split_at(2000);
        // Read and write, so opening does not wait for the installer.
        let mut feed = std::fs::OpenOptions::new()
            .read(true)
            .write(true)
            .open(&slow)
            .unwrap();
        feed.write_all(start).unwrap();
        let mut slower = install(&slow, first);
        let copying = || {
            std::fs::read_dir(&dir).unwrap().flatten().any(|entry| {
                entry.file_name().to_string_lossy().contains(".tst-new")
                    && entry.metadata().is_ok_and(|m| m.len() > 0)
            })
        };
        wait_until("the first never copied", &copying);
        let mut quicker = install(&quick, second);
        // Long enough for it to finish, if it did not wait for its turn.
        std::thread::sleep(Duration::from_millis(400));
        feed.write_all(rest).unwrap();
        drop(feed);
        assert!(slower.wait().unwrap().success());
        assert!(quicker.wait().unwrap().success());
        assert_eq!(std::fs::read_to_string(&dest).unwrap(), app(stays));
        assert!(!copying(), "a temporary copy was left behind");
        assert!(!left.exists());
        assert!(other.exists());
        wait_until("one did not reopen", &|| {
            std::fs::read_to_string(&opened).is_ok_and(|text| text.lines().count() == 2)
        });
        let _ = std::fs::remove_dir_all(&dir);
    }
}
