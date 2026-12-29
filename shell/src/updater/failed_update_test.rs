//! An update that cannot be installed (TD-5583): the app comes back, and it
//! says why. The Windows script is only read here; there is no PowerShell.

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use super::plan::{install_failed_detail, last_try_detail};
use super::stage::{failure_note, take_failure, Failure};

fn data_dir(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("tst-5583-{name}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(dir.join("updates")).unwrap();
    dir
}

fn wait_for(path: &Path) {
    let deadline = Instant::now() + Duration::from_secs(20);
    while !path.exists() {
        assert!(Instant::now() < deadline, "the app did not come back");
        std::thread::sleep(Duration::from_millis(20));
    }
}

/// The process id of a window that has quit.
fn gone() -> String {
    let mut child = Command::new("true").spawn().unwrap();
    let pid = child.id();
    child.wait().unwrap();
    pid.to_string()
}

#[cfg(target_os = "linux")]
#[test]
fn a_linux_update_that_fails_opens_the_old_app_again() {
    let data = data_dir("appimage");
    let (opened, app) = (data.join("opened"), data.join("TST-Desk.AppImage"));
    let old = format!("#!/bin/sh\necho > '{}'\n", opened.display());
    std::fs::write(&app, &old).unwrap();
    assert!(Command::new("chmod")
        .arg("+x")
        .arg(&app)
        .status()
        .unwrap()
        .success());
    let script = data.join("helper.sh");
    std::fs::write(&script, super::apply::APPIMAGE_HELPER).unwrap();
    let ran = Command::new("/bin/bash")
        .arg(&script)
        .args([gone(), "/nonexistent/TST-Desk.AppImage".into()])
        .arg(&app)
        .arg("0.5.99")
        .arg(data.join("updates/record"))
        .arg(failure_note(&data.join("updates")))
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    assert!(ran.unwrap().success());
    wait_for(&opened);
    assert_eq!(std::fs::read_to_string(&app).unwrap(), old);
    let failure = take_failure(&data).unwrap();
    assert_eq!(failure.version, "0.5.99");
    assert!(failure.why.contains("No such file"), "{}", failure.why);
    // Told once.
    assert_eq!(take_failure(&data), None);
    // It does not count as the version that was installed here.
    assert_eq!(
        std::fs::read_to_string(data.join("updates/record")).unwrap(),
        ""
    );
    let _ = std::fs::remove_dir_all(&data);
}

/// The macOS script with stand-ins for `ditto`, `xattr` and `open`.
#[cfg(unix)]
#[test]
fn a_mac_update_that_fails_puts_the_old_app_back_and_opens_it() {
    for works in [false, true] {
        let data = data_dir(if works { "mac-ok" } else { "mac-failed" });
        let bin = data.join("bin");
        std::fs::create_dir_all(&bin).unwrap();
        let ditto = if works {
            r#"cp -R "$1" "$2""#
        } else {
            r#"mkdir "$2"; echo half > "$2/half"; echo 'No space left on device' >&2; exit 1"#
        };
        let open = format!(r#"echo "$1" > '{}'"#, data.join("opened").display());
        for (name, body) in [("ditto", ditto), ("xattr", ""), ("open", open.as_str())] {
            let tool = bin.join(name);
            std::fs::write(&tool, format!("#!/bin/sh\n{body}\n")).unwrap();
            assert!(Command::new("chmod")
                .arg("+x")
                .arg(&tool)
                .status()
                .unwrap()
                .success());
        }
        let (new, app) = (data.join("new.app"), data.join("TST Desk.app"));
        for (dir, tag) in [(&new, "new"), (&app, "old")] {
            std::fs::create_dir_all(dir).unwrap();
            std::fs::write(dir.join("version"), tag).unwrap();
        }
        let script = data.join("helper.sh");
        std::fs::write(&script, super::apply::MACOS_HELPER).unwrap();
        let path = format!("{}:{}", bin.display(), std::env::var("PATH").unwrap());
        Command::new("/bin/bash")
            .arg(&script)
            .arg(gone())
            .args([&new, &app])
            .arg("0.5.99")
            .arg(failure_note(&data.join("updates")))
            .env("PATH", path)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .unwrap();
        wait_for(&data.join("opened"));
        let version = std::fs::read_to_string(app.join("version")).unwrap();
        assert_eq!(version, if works { "new" } else { "old" });
        assert!(!app.join("half").exists());
        assert!(!data.join(".TST Desk.app.previous").exists());
        let failure = take_failure(&data).map(|f| f.why);
        let expected = (!works).then(|| "No space left on device".to_string());
        assert_eq!(failure, expected);
        let _ = std::fs::remove_dir_all(&data);
    }
}

/// As PowerShell writes it: a byte order mark and Windows line ends.
#[test]
fn a_note_from_windows_is_read_and_put_in_words() {
    let data = data_dir("note");
    let note = failure_note(&data.join("updates"));
    let text = "\u{feff}0.5.99\r\nthe installer ended with code 1618\r\n";
    std::fs::write(&note, text).unwrap();
    let Failure { version, why } = take_failure(&data).unwrap();
    assert_eq!(
        install_failed_detail(&version, "0.5.21", &why),
        "TST Desk 0.5.99 was not installed: the installer ended with code 1618 \
         (Windows was installing something else). You still have 0.5.21."
    );
    assert_eq!(
        last_try_detail(&version, "Access is denied."),
        "The last try to install 0.5.99 failed: Access is denied."
    );
    std::fs::write(&note, "").unwrap();
    assert_eq!(take_failure(&data), None);
    let _ = std::fs::remove_dir_all(&data);
}
