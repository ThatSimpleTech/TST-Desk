//! An engine that outlives its window (TD-5603): who looks after it, how it
//! ends, and what becomes of one of another version. The engine is a stand-in
//! process ([`outliving_engine.py`]) with the faces agreed with `core/tstd`.

use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use tokio::process::{Child, Command};

use super::keeper::Keeper;
use super::replace::VERSION;
use super::{outliving_handle, pid_is_alive, run_supervision, spawn_daemon_with, DaemonHandle};

const ENGINE: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/src/daemon/outliving_engine.py"
);
/// What the windows were told, in order.
type Told = Arc<Mutex<Vec<serde_json::Value>>>;

struct Folder(PathBuf);

impl Folder {
    fn new() -> Self {
        static N: AtomicU32 = AtomicU32::new(0);
        let n = N.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!("tst-5603-{}-{n}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        Self(dir)
    }

    fn write(&self, name: &str, text: &str) {
        std::fs::write(self.0.join(name), text).unwrap();
    }

    /// The lines of `heard` that say *what*.
    fn heard(&self, what: &str) -> Vec<serde_json::Value> {
        let text = std::fs::read_to_string(self.0.join("heard")).unwrap_or_default();
        text.lines()
            .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap())
            .filter(|line| line["what"] == what)
            .collect()
    }

    /// An engine that some window started, or nobody.
    async fn engine(&self, version: &str, window: Option<u32>, outlive: bool) -> Child {
        let mut cmd = Command::new("python3");
        cmd.arg(ENGINE).arg(version).arg("--data-dir").arg(&self.0);
        if let Some(pid) = window {
            cmd.arg("--parent-pid").arg(pid.to_string());
        }
        if outlive {
            cmd.arg("--outlive");
        }
        let child = cmd
            .process_group(0)
            .stdout(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .unwrap();
        until("an engine", || self.0.join("port.json").exists()).await;
        child
    }

    /// A window, whose own engine would be of this app's version.
    fn window(&self) -> (DaemonHandle, Told) {
        self.window_with(&["python3", ENGINE, VERSION])
    }

    fn window_with(&self, engine: &[&str]) -> (DaemonHandle, Told) {
        let told: Told = Arc::default();
        let list = told.clone();
        let engine: Vec<String> = engine.iter().map(|word| word.to_string()).collect();
        let handle = outliving_handle(
            Arc::new(move |status| list.lock().unwrap().push(status.clone())),
            self.0.clone(),
            move |dir: &Path, outlive| {
                let mut argv = engine.clone();
                argv.extend(outlive.then(|| "--outlive".to_string()));
                spawn_daemon_with(dir, &argv)
            },
        );
        tokio::spawn(run_supervision(handle.clone()));
        (handle, told)
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

async fn until(what: &str, done: impl Fn() -> bool) {
    let started = Instant::now();
    while !done() {
        assert!(started.elapsed() < Duration::from_secs(25), "never: {what}");
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
}

fn connected(told: &Told) -> usize {
    let told = told.lock().unwrap();
    told.iter().filter(|s| s["state"] == "connected").count()
}

fn last(told: &Told) -> serde_json::Value {
    told.lock().unwrap().last().cloned().unwrap_or_default()
}

fn states(told: &Told) -> Vec<String> {
    let told = told.lock().unwrap();
    told.iter()
        .map(|s| s["state"].as_str().unwrap().to_string())
        .collect()
}

/// The process id of a window that has crashed.
fn crashed_window() -> u32 {
    let mut child = std::process::Command::new("true").spawn().unwrap();
    child.wait().unwrap();
    child.id()
}

async fn quit(window: &DaemonHandle) {
    window.request_shutdown();
    window.wait_for_done().await;
}

#[tokio::test]
async fn the_next_window_finds_the_running_engine_and_looks_after_it() {
    let folder = Folder::new();
    folder.write("work", "2");
    let mut left = folder.engine(VERSION, Some(crashed_window()), true).await;
    let pid = left.id().unwrap();

    let (window, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    assert_eq!(window.child_pid(), Some(pid));
    assert_eq!(last(&told)["shared"], false);
    assert_eq!(window.work_at_stake().await, Some(2));
    assert_eq!(folder.heard("start").len(), 1, "a second engine");

    quit(&window).await;
    assert!(left.wait().await.unwrap().success());
    let asked = folder.heard("shutdown");
    assert_eq!(asked.len(), 1);
    assert!(
        asked[0].get("stop_work").is_none(),
        "its work goes on later"
    );
}

/// It is watched as one of its own: started again when it dies.
#[tokio::test]
async fn an_engine_that_was_taken_over_is_started_again_when_it_dies() {
    let folder = Folder::new();
    folder.write("work", "1");
    let mut left = folder.engine(VERSION, Some(crashed_window()), true).await;
    let pid = left.id().unwrap();
    let (window, told) = folder.window();
    until("connected", || connected(&told) == 1).await;

    left.kill().await.unwrap();
    until("the next engine", || connected(&told) == 2).await;
    assert!(window.child_pid().is_some_and(|next| next != pid));
    assert!(states(&told).contains(&"crashed".to_string()));
    quit(&window).await;
}

#[tokio::test]
async fn a_second_window_takes_over_once_the_first_is_gone() {
    let folder = Folder::new();
    folder.write("work", "1");
    let first = Keeper::take(&folder.0).unwrap();
    let mut engine = folder.engine(VERSION, Some(std::process::id()), true).await;
    let (second, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    assert_eq!(second.child_pid(), None);
    assert_eq!(last(&told)["shared"], true);

    drop(first);
    until("it was taken over", || second.child_pid().is_some()).await;
    until("the windows know", || last(&told)["shared"] == false).await;
    assert_eq!(states(&told), ["starting", "connected", "connected"]);
    quit(&second).await;
    assert!(engine.wait().await.unwrap().success());
}

/// The window that starts an engine has it, also when a second one looks.
#[tokio::test]
async fn a_second_window_leaves_the_engine_of_a_living_one_alone() {
    let folder = Folder::new();
    let (first, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    let (second, told) = folder.window();
    until("attached", || connected(&told) == 1).await;
    // Longer than it waits before it takes over.
    tokio::time::sleep(Duration::from_secs(8)).await;
    assert_eq!(second.child_pid(), None);
    quit(&second).await;
    assert!(folder.heard("shutdown").is_empty());
    let pid = first.child_pid().unwrap();
    assert!(pid_is_alive(pid));
    quit(&first).await;
    assert!(!pid_is_alive(pid));
}

#[tokio::test]
async fn stop_everything_says_that_nothing_goes_on_later() {
    for left_behind in [false, true] {
        let folder = Folder::new();
        folder.write("work", "2");
        let _left = match left_behind {
            true => Some(folder.engine(VERSION, Some(crashed_window()), true).await),
            false => None,
        };
        let (window, told) = folder.window();
        until("connected", || connected(&told) == 1).await;
        window.stop_everything();
        window.wait_for_done().await;
        let asked = folder.heard("shutdown");
        assert_eq!(asked.len(), 1);
        assert_eq!(asked[0]["stop_work"], true, "left behind: {left_behind}");
    }
}

/// `tst` started it, so a plain quit leaves it; "everything" means it too.
#[tokio::test]
async fn stop_everything_ends_an_engine_that_nobody_else_has() {
    for everything in [false, true] {
        let folder = Folder::new();
        let mut engine = folder.engine(VERSION, None, false).await;
        let (window, told) = folder.window();
        until("connected", || connected(&told) == 1).await;
        assert_eq!(window.child_pid(), None);
        match everything {
            true => window.stop_everything(),
            false => window.request_shutdown(),
        }
        window.wait_for_done().await;
        assert_eq!(engine.try_wait().unwrap().is_some(), everything);
        assert_eq!(folder.heard("shutdown").len(), usize::from(everything));
    }
}

/// The engine of today, and any from before TD-5603.
#[tokio::test]
async fn an_engine_that_does_not_know_the_option_is_started_without_it() {
    let folder = Folder::new();
    let engine = ["python3", ENGINE, "-", "--refuses-outlive"];
    let (window, told) = folder.window_with(&engine);
    until("connected", || connected(&told) == 1).await;
    assert_eq!(states(&told), ["starting", "starting", "connected"]);
    assert_eq!(folder.heard("start")[0]["outlive"], false);
    // Known from now on.
    window.start_again();
    until("a second engine", || connected(&told) == 2).await;
    assert_eq!(states(&told)[3..], ["starting", "starting", "connected"]);
    quit(&window).await;
}

/// A packaged engine is two processes, and the port file names the second.
#[tokio::test]
async fn a_packaged_engine_is_taken_over_with_the_process_before_it() {
    let folder = Folder::new();
    folder.write("work", "1");
    let gone = crashed_window().to_string();
    let run = format!(
        r#"python3 '{ENGINE}' {VERSION} --data-dir "$0" --parent-pid {gone} --outlive; echo > "$0/tidied""#
    );
    let mut first = Command::new("sh")
        .args(["-c", &run])
        .arg(&folder.0)
        .process_group(0)
        .kill_on_drop(true)
        .spawn()
        .unwrap();
    let (window, told) = {
        until("an engine", || folder.0.join("port.json").exists()).await;
        folder.window()
    };
    until("connected", || connected(&told) == 1).await;
    assert_eq!(window.child_pid(), first.id());
    let engine = folder.heard("start")[0]["pid"].as_u64().unwrap() as u32;
    assert_ne!(Some(engine), first.id());
    // The first one may tidy up after the second: 90 MB of unpacked files.
    quit(&window).await;
    assert!(folder.0.join("tidied").exists());
    assert!(first.wait().await.unwrap().success());
}

#[tokio::test]
async fn an_engine_of_another_version_gives_way_between_two_steps() {
    let folder = Folder::new();
    folder.write("work", "1");
    folder.write("step", "npm test");
    let mut old = folder.engine("0.0.1", Some(crashed_window()), true).await;
    let (window, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    until("asked", || !folder.heard("drain").is_empty()).await;
    tokio::time::sleep(Duration::from_millis(500)).await;
    assert!(
        folder.heard("shutdown").is_empty(),
        "in the middle of a step"
    );

    std::fs::remove_file(folder.0.join("step")).unwrap();
    until("the new engine", || connected(&told) == 2).await;
    assert!(old.wait().await.unwrap().success());
    assert_eq!(folder.heard("drain")[0]["between_steps"], true);
    assert!(folder.heard("shutdown")[0].get("stop_work").is_none());
    let engine = window.conn_info().unwrap();
    assert_eq!(engine.engine_version.as_deref(), Some(VERSION));
    // One after the other, and the work was left for the new one.
    let order: Vec<_> = std::fs::read_to_string(folder.0.join("heard"))
        .unwrap()
        .lines()
        .filter_map(|line| {
            let line: serde_json::Value = serde_json::from_str(line).unwrap();
            let what = line["what"].as_str().unwrap().to_string();
            ["start", "end"].contains(&&*what).then_some(what)
        })
        .collect();
    assert_eq!(order, ["start", "end", "start"]);
    assert_eq!(window.work_at_stake().await, Some(1));
    quit(&window).await;
}

/// An engine from before TD-5603 can't go on with a turn. `tst` started this
/// one, so no window has it.
#[tokio::test]
async fn an_older_engine_gives_way_when_its_work_is_done() {
    let folder = Folder::new();
    folder.write("work", "1");
    let mut old = folder.engine("-", None, false).await;
    let (window, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    until("looked twice", || folder.heard("list_sessions").len() > 1).await;
    assert!(folder.heard("shutdown").is_empty());
    assert!(folder.heard("drain").is_empty(), "messages were held back");

    folder.write("work", "0");
    until("the new engine", || connected(&told) == 2).await;
    assert!(old.wait().await.unwrap().success());
    assert!(window.child_pid().is_some());
    quit(&window).await;
}

/// That window would start the same engine again.
#[tokio::test]
async fn an_older_engine_of_a_living_window_is_left_alone() {
    let folder = Folder::new();
    let mut old = folder.engine("-", Some(std::process::id()), false).await;
    let (window, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    tokio::time::sleep(Duration::from_secs(12)).await;
    assert!(old.try_wait().unwrap().is_none());
    assert!(folder.heard("shutdown").is_empty() && folder.heard("drain").is_empty());
    quit(&window).await;
    assert!(old.try_wait().unwrap().is_none());
}

/// The app is opened again in the moment in which the engine it left ends.
#[tokio::test]
async fn an_engine_that_is_just_ending_makes_room_for_one() {
    let folder = Folder::new();
    let mut old = folder.engine(VERSION, Some(std::process::id()), true).await;
    // SAFETY: a signal to a process this test started.
    unsafe { libc::kill(old.id().unwrap() as i32, libc::SIGTERM) };
    let (window, told) = folder.window();
    until("connected", || connected(&told) > 0).await;
    until("its own", || window.child_pid().is_some()).await;
    assert!(old.wait().await.unwrap().success());
    assert_eq!(folder.heard("start").len(), 2);
    quit(&window).await;
}

/// An AppImage's folder is there for as long as somebody holds the file that
/// its first process left open. The engine must inherit it.
#[tokio::test]
async fn the_engine_keeps_the_files_open_that_the_app_was_started_with() {
    use std::os::fd::{AsRawFd, FromRawFd};
    let folder = Folder::new();
    let file = std::fs::File::create(folder.0.join("mount")).unwrap();
    // SAFETY: a copy without close-on-exec, owned by the next line.
    let left_open = unsafe { libc::dup(file.as_raw_fd()) };
    let _owned = unsafe { std::fs::File::from_raw_fd(left_open) };
    let look = format!(r#"readlink /proc/self/fd/{left_open} > "$1/seen""#);
    let argv = ["/bin/sh", "-c", &look].map(String::from);
    let mut engine = spawn_daemon_with(&folder.0, &argv).unwrap();
    engine.wait().await.unwrap();
    if cfg!(target_os = "linux") {
        let seen = std::fs::read_to_string(folder.0.join("seen")).unwrap();
        assert_eq!(Path::new(seen.trim()), folder.0.join("mount"));
    }
}
