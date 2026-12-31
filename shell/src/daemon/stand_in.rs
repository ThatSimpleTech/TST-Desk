//! A stand-in engine ([`outliving_engine.py`]) and windows for it (TD-5603),
//! for the tests of what becomes of an engine and of its work.

use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use futures_util::{SinkExt, StreamExt};
use tokio::process::{Child, Command};
use tokio_tungstenite::tungstenite::Message;

use super::replace::VERSION;
use super::{outliving_handle, run_supervision, spawn_daemon_with, DaemonHandle};

pub(crate) const ENGINE: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/src/daemon/outliving_engine.py"
);
/// What the windows were told, in order.
pub(crate) type Told = Arc<Mutex<Vec<serde_json::Value>>>;

pub(crate) struct Folder(pub(crate) PathBuf);

impl Folder {
    pub(crate) fn new() -> Self {
        static N: AtomicU32 = AtomicU32::new(0);
        let n = N.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!("tst-5603-{}-{n}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        Self(dir)
    }

    pub(crate) fn write(&self, name: &str, text: &str) {
        std::fs::write(self.0.join(name), text).unwrap();
    }

    /// The lines of `heard` that say *what*.
    pub(crate) fn heard(&self, what: &str) -> Vec<serde_json::Value> {
        let text = std::fs::read_to_string(self.0.join("heard")).unwrap_or_default();
        text.lines()
            .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap())
            .filter(|line| line["what"] == what)
            .collect()
    }

    /// An engine that some window started, or nobody.
    pub(crate) async fn engine(&self, version: &str, window: Option<u32>, outlive: bool) -> Child {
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
    pub(crate) fn window(&self) -> (DaemonHandle, Told) {
        self.window_with(&["python3", ENGINE, VERSION])
    }

    pub(crate) fn window_with(&self, engine: &[&str]) -> (DaemonHandle, Told) {
        self.window_as_on(cfg!(windows), engine)
    }

    /// *windows*: as on Windows, where a starting engine can't be dropped.
    pub(crate) fn window_as_on(&self, windows: bool, engine: &[&str]) -> (DaemonHandle, Told) {
        let told: Told = Arc::default();
        let list = told.clone();
        let engine: Vec<String> = engine.iter().map(|word| word.to_string()).collect();
        let mut handle = outliving_handle(
            Arc::new(move |status| list.lock().unwrap().push(status.clone())),
            self.0.clone(),
            move |dir: &Path, outlive| {
                let mut argv = engine.clone();
                argv.extend(outlive.then(|| "--outlive".to_string()));
                spawn_daemon_with(dir, &argv)
            },
        );
        handle.starts_cannot_be_dropped = windows;
        tokio::spawn(run_supervision(handle.clone()));
        (handle, told)
    }
}

/// What the engine of *window* answers to a message a person sends now.
pub(crate) async fn send_a_message(window: &DaemonHandle) -> serde_json::Value {
    let engine = window.conn_info().unwrap();
    let mut ws = super::connect_handshake(engine.port, &engine.token)
        .await
        .unwrap();
    let message = r#"{"type":"user_message","content":"hello"}"#;
    ws.send(Message::Text(message.into())).await.unwrap();
    let answer = tokio::time::timeout(Duration::from_secs(25), ws.next()).await;
    match answer.expect("an answer") {
        Some(Ok(Message::Text(answer))) => serde_json::from_str(&answer).unwrap(),
        other => panic!("{other:?}"),
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

pub(crate) async fn until(what: &str, done: impl Fn() -> bool) {
    let started = Instant::now();
    while !done() {
        assert!(started.elapsed() < Duration::from_secs(25), "never: {what}");
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
}

pub(crate) fn connected(told: &Told) -> usize {
    let told = told.lock().unwrap();
    told.iter().filter(|s| s["state"] == "connected").count()
}

pub(crate) fn last(told: &Told) -> serde_json::Value {
    told.lock().unwrap().last().cloned().unwrap_or_default()
}

pub(crate) fn states(told: &Told) -> Vec<String> {
    let told = told.lock().unwrap();
    told.iter()
        .map(|s| s["state"].as_str().unwrap().to_string())
        .collect()
}

/// The process id of a window that has crashed.
pub(crate) fn crashed_window() -> u32 {
    let mut child = std::process::Command::new("true").spawn().unwrap();
    child.wait().unwrap();
    child.id()
}

pub(crate) async fn quit(window: &DaemonHandle) {
    window.request_shutdown();
    window.wait_for_done().await;
}
