//! The installer and an engine that outlives the app (TD-5603): the new
//! version opens only once the old engine is gone. The macOS script runs with
//! stand-ins for its tools; the Windows script is only read here.
#![cfg(unix)]

use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

struct Install {
    dir: PathBuf,
}

impl Install {
    fn new(name: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("tst-5603-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("bin")).unwrap();
        Self { dir }
    }

    fn path(&self, name: &str) -> PathBuf {
        self.dir.join(name)
    }

    fn program(&self, name: &str, body: &str) -> PathBuf {
        use std::os::unix::fs::PermissionsExt;
        let path = self.path(name);
        std::fs::write(&path, format!("#!/bin/sh\n{body}\n")).unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o755)).unwrap();
        path
    }

    /// Notes the order of the engine's end and the app's start.
    fn note(&self, what: &str) -> String {
        format!("echo {what} >> '{}'", self.path("order").display())
    }

    /// Runs on for *secs*, or until it is asked to stop.
    fn engine(&self, secs: u32) -> Child {
        use std::os::unix::process::CommandExt;
        let body = format!(
            "trap '{}; exit' TERM\nn=0\nwhile [ $n -lt {} ]; do sleep 0.1; n=$((n+1)); done\n{}",
            self.note("engine-stopped").replace('\'', r#"'"'"'"#),
            secs * 10,
            self.note("engine-done"),
        );
        let program = self.program("tstd", &body);
        // Not started itself: a test beside this one that forks just now still
        // has the new file open for writing ("Text file busy").
        let child = Command::new("/bin/sh")
            .arg(program)
            .args(["--parent-pid", "1"])
            .process_group(0)
            .spawn()
            .unwrap();
        std::thread::sleep(Duration::from_millis(300));
        child
    }

    fn run(&self, script: &str, args: &[&str]) {
        let helper = self.path("helper.sh");
        std::fs::write(&helper, script).unwrap();
        let path = format!(
            "{}:{}",
            self.path("bin").display(),
            std::env::var("PATH").unwrap()
        );
        let ran = Command::new("/bin/bash")
            .arg(&helper)
            .args(args)
            .env("PATH", path)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        assert!(ran.unwrap().success());
    }

    fn order(&self) -> Vec<String> {
        let deadline = Instant::now() + Duration::from_secs(20);
        loop {
            let text = std::fs::read_to_string(self.path("order")).unwrap_or_default();
            if text.contains("app") {
                return text.lines().map(String::from).collect();
            }
            assert!(Instant::now() < deadline, "the app did not open: {text}");
            std::thread::sleep(Duration::from_millis(20));
        }
    }
}

impl Drop for Install {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

/// The process id of a window that has quit.
fn gone() -> String {
    let mut child = Command::new("true").spawn().unwrap();
    child.wait().unwrap();
    child.id().to_string()
}

fn text(path: &Path) -> &str {
    path.to_str().unwrap()
}

/// In a thread of its own, so that an engine that ended is gone at once.
fn reap(mut engine: Child) -> (String, std::thread::JoinHandle<()>) {
    let pid = engine.id().to_string();
    let wait = std::thread::spawn(move || {
        engine.wait().unwrap();
    });
    (pid, wait)
}

#[test]
fn the_new_version_opens_when_the_old_engine_has_ended() {
    for (secs, end) in [(1, "engine-done"), (60, "engine-stopped")] {
        let install = Install::new(&format!("appimage-{secs}"));
        let new = install.program("new", &install.note(r#"app "$@""#));
        let app = install.program("app", "exit 1");
        let (engine, ended) = reap(install.engine(secs));
        let (record, note) = (install.path("record"), install.path("note"));
        install.run(
            super::apply::APPIMAGE_HELPER,
            &[
                &gone(),
                text(&new),
                text(&app),
                "0.5.99",
                text(&record),
                text(&note),
                &engine,
                "--background",
                "--keep-working",
            ],
        );
        assert_eq!(install.order(), [end, "app --background --keep-working"]);
        ended.join().unwrap();
        assert!(!note.exists());
    }
}

#[test]
fn the_mac_script_waits_for_it_too() {
    let install = Install::new("mac");
    install.program("bin/ditto", r#"cp -R "$1" "$2""#);
    install.program("bin/xattr", "");
    install.program("bin/open", &install.note(r#"app "$@""#));
    let (new, app) = (install.path("new.app"), install.path("TST-Desk.app"));
    std::fs::create_dir_all(&new).unwrap();
    std::fs::create_dir_all(&app).unwrap();
    let (engine, ended) = reap(install.engine(1));
    let note = install.path("note");
    let args = [
        &gone(),
        text(&new),
        text(&app),
        "0.5.99",
        text(&note),
        &engine,
    ];
    install.run(super::apply::MACOS_HELPER, &args);
    let opened = format!("app {}", app.display());
    assert_eq!(install.order(), ["engine-done".to_string(), opened.clone()]);
    ended.join().unwrap();

    // Without a window, and with an engine that is gone.
    std::fs::remove_file(install.path("order")).unwrap();
    std::fs::create_dir_all(&new).unwrap();
    let args = [
        &gone(),
        text(&new),
        text(&app),
        "0.5.99",
        text(&note),
        &gone(),
        "--background",
        "--keep-working",
    ];
    install.run(super::apply::MACOS_HELPER, &args);
    let opened = format!("{opened} --args --background --keep-working");
    assert_eq!(install.order(), [opened]);
}

/// Its number may belong to some other program by then.
#[test]
fn another_program_with_the_engines_number_is_left_alone() {
    let install = Install::new("reused");
    let new = install.program("new", &install.note("app"));
    let app = install.program("app", "exit 1");
    let mut other = Command::new("sleep").arg("30").spawn().unwrap();
    let began = Instant::now();
    let record = install.path("record");
    let args = [
        &gone(),
        text(&new),
        text(&app),
        "0.5.99",
        text(&record),
        "/dev/null",
        &other.id().to_string(),
    ];
    install.run(super::apply::APPIMAGE_HELPER, &args);
    assert_eq!(install.order(), ["app"]);
    assert!(began.elapsed() < Duration::from_secs(8));
    assert!(other.try_wait().unwrap().is_none(), "it was stopped");
    let _ = other.kill();
    let _ = other.wait();
}

#[test]
fn the_windows_script_waits_before_it_installs() {
    let script = super::apply::WINDOWS_HELPER;
    let wait = script.find("Get-Process -Id $EnginePid").unwrap();
    assert!(wait < script.find("$program = ").unwrap());
    for argument in ["--background", "--keep-working"] {
        let switch = super::apply::windows_switches(&[argument]);
        let name = switch[0].trim_start_matches('-');
        assert!(script.contains(&format!("[switch]${name}")));
        let given = format!(r#"if (${name}) {{ $again += "{argument}" }}"#);
        assert!(script.contains(&given), "{given}");
    }
    assert!(super::apply::windows_switches(&[]).is_empty());
    assert!(script.contains("-ArgumentList $again"));
}
