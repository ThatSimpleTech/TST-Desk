//! The supervision loop as a whole (TD-5583), with a websocket of the test
//! as the engine's port and a `sleep` as its process.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use futures_util::{SinkExt, StreamExt};
use tokio::process::{Child, Command};
use tokio_tungstenite::tungstenite::Message;

use super::{
    new_handle, pid_is_alive, run_supervision, AtStake, DaemonHandle, DaemonStatus, Spawn,
};

/// What the windows were told, in order.
type Told = Arc<Mutex<Vec<(String, u64)>>>;

fn host(dir: &Path, spawn: Spawn) -> (DaemonHandle, Told) {
    let told: Told = Arc::default();
    let list = told.clone();
    let handle = new_handle(
        Arc::new(move |status| {
            let state = status["state"].as_str().unwrap().to_string();
            let restart = status["restart"].as_u64().unwrap();
            list.lock().unwrap().push((state, restart));
        }),
        spawn,
        dir.to_path_buf(),
    );
    tokio::spawn(run_supervision(handle.clone()));
    (handle, told)
}

fn scratch() -> PathBuf {
    static N: AtomicU32 = AtomicU32::new(0);
    let n = N.fetch_add(1, Ordering::Relaxed);
    let dir = std::env::temp_dir().join(format!("tstd-supervision-{}-{n}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

/// The engine's end of the connections: greets, notes each message, and says
/// that two agents are working.
struct Port {
    number: u16,
    heard: Arc<Mutex<Vec<String>>>,
    opened: Arc<AtomicUsize>,
    closed: Arc<AtomicUsize>,
}

impl Port {
    async fn open() -> Self {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let number = listener.local_addr().unwrap().port();
        let heard: Arc<Mutex<Vec<String>>> = Arc::default();
        let (opened, closed) = <(Arc<AtomicUsize>, Arc<AtomicUsize>)>::default();
        let (notes, begins, ends) = (heard.clone(), opened.clone(), closed.clone());
        tokio::spawn(async move {
            while let Ok((stream, _)) = listener.accept().await {
                begins.fetch_add(1, Ordering::SeqCst);
                let (notes, ends) = (notes.clone(), ends.clone());
                tokio::spawn(async move {
                    // A window that is quit may drop one half open.
                    let Ok(mut ws) = tokio_tungstenite::accept_async(stream).await else {
                        ends.fetch_add(1, Ordering::SeqCst);
                        return;
                    };
                    while let Some(Ok(message)) = ws.next().await {
                        let Message::Text(text) = message else {
                            continue;
                        };
                        let event: serde_json::Value = serde_json::from_str(&text).unwrap();
                        let kind = event["type"].as_str().unwrap().to_string();
                        let answer = match kind.as_str() {
                            "hello" => r#"{"type":"hello_ack"}"#,
                            "list_sessions" => {
                                r#"{"type":"session_list","sessions":[{"busy":true},{"busy":true},{"busy":false}]}"#
                            }
                            _ => "",
                        };
                        notes.lock().unwrap().push(kind);
                        if !answer.is_empty() {
                            let _ = ws.send(Message::Text(answer.into())).await;
                        }
                    }
                    ends.fetch_add(1, Ordering::SeqCst);
                });
            }
        });
        Self {
            number,
            heard,
            opened,
            closed,
        }
    }

    fn heard(&self, kind: &str) -> bool {
        self.heard.lock().unwrap().iter().any(|k| k == kind)
    }

    /// Starts "the engine": a process, and the port file that names it.
    fn engine(&self, dir: &Path, secs: &str, own_group: bool) -> Child {
        let mut cmd = Command::new("sleep");
        cmd.arg(secs).kill_on_drop(true);
        if own_group {
            cmd.process_group(0);
        }
        let child = cmd.spawn().unwrap();
        std::fs::write(
            dir.join("port.json"),
            format!(
                r#"{{"port": {}, "token": "t", "pid": {}}}"#,
                self.number,
                child.id().unwrap()
            ),
        )
        .unwrap();
        child
    }
}

async fn until(what: &str, done: impl Fn() -> bool) {
    let started = Instant::now();
    while !done() {
        assert!(started.elapsed() < Duration::from_secs(20), "never: {what}");
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
}

fn connected(h: &DaemonHandle) -> bool {
    matches!(h.status(), DaemonStatus::Connected { .. })
}

fn no_spawn() -> Spawn {
    Arc::new(|_| panic!("there is an engine already"))
}

/// known-two-windows: quitting one of two windows ended the engine, and the
/// work of the agents that the other one showed.
#[tokio::test]
async fn a_window_that_only_attached_leaves_the_engine_running() {
    let dir = scratch();
    let port = Port::open().await;
    let mut engine = port.engine(&dir, "60", true);
    let (h, _) = host(&dir, no_spawn());
    until("attached", || connected(&h)).await;

    let started = Instant::now();
    h.request_shutdown();
    h.wait_for_done().await;
    assert!(
        started.elapsed() < Duration::from_secs(3),
        "{:?}",
        started.elapsed()
    );
    // Two of them: a window also asks an engine that names no version whether
    // it is at work (TD-5603), and may be quit in the middle of it.
    until("the connections were closed", || {
        let closed = port.closed.load(Ordering::SeqCst);
        closed > 0 && closed == port.opened.load(Ordering::SeqCst)
    })
    .await;
    assert!(!port.heard("shutdown"), "the engine was told to stop");
    assert!(
        engine.try_wait().unwrap().is_none(),
        "the engine was stopped"
    );
}

/// The same for a system quit (Dock, logout), which asks and kills by itself.
#[tokio::test]
async fn a_system_quit_has_nothing_to_stop_in_another_windows_engine() {
    let dir = scratch();
    let port = Port::open().await;
    let mut engine = port.engine(&dir, "60", true);
    let (h, _) = host(&dir, no_spawn());
    until("attached", || connected(&h)).await;

    assert_eq!(h.child_pid(), None);
    assert!(h.exit_socket.take().is_none());
    h.claim_system_exit();
    h.wait_for_done().await;
    assert!(!port.heard("shutdown"));
    assert!(engine.try_wait().unwrap().is_none());
}

/// Its own engine is stopped as before, and asked first what it is doing.
#[tokio::test]
async fn a_window_stops_the_engine_it_started_and_knows_what_that_costs() {
    let dir = scratch();
    let port = Arc::new(Port::open().await);
    let start = port.clone();
    let (h, _) = host(&dir, Arc::new(move |dir| Ok(start.engine(dir, "60", true))));
    until("connected", || connected(&h)).await;

    assert_eq!(h.work_at_stake().await, AtStake::Agents(2));
    let pid = h.child_pid().unwrap();
    h.request_shutdown();
    until("asked to stop", || port.heard("shutdown")).await;
    h.wait_for_done().await;
    assert!(!pid_is_alive(pid));
}

#[tokio::test]
async fn nothing_is_at_stake_in_another_windows_engine() {
    let dir = scratch();
    let port = Port::open().await;
    let _engine = port.engine(&dir, "60", true);
    let (h, _) = host(&dir, no_spawn());
    until("attached", || connected(&h)).await;
    assert_eq!(h.work_at_stake().await, AtStake::Agents(0));
}

/// u-three-restarts: after three failed starts the host gave up for good.
#[tokio::test(start_paused = true)]
async fn failed_starts_are_tried_again_and_the_button_starts_at_once() {
    let dir = scratch();
    let tries = Arc::new(AtomicUsize::new(0));
    let count = tries.clone();
    let (h, told) = host(
        &dir,
        Arc::new(move |_| {
            count.fetch_add(1, Ordering::SeqCst);
            Err("no engine".into())
        }),
    );
    // At 0, 0.5, 1.5, 3, 33, 93, 213 and 453 seconds.
    tokio::time::sleep(Duration::from_secs(600)).await;
    assert_eq!(tries.load(Ordering::SeqCst), 8);
    assert_eq!(h.status(), DaemonStatus::Crashed { restart: 8 });
    assert_eq!(h.said.lock().unwrap()["state"], "crashed");
    assert!(told
        .lock()
        .unwrap()
        .iter()
        .all(|(state, _)| state != "stopped"));

    told.lock().unwrap().clear();
    h.start_again();
    tokio::time::sleep(Duration::from_millis(100)).await;
    assert_eq!(tries.load(Ordering::SeqCst), 9);
    // The count begins anew, and so do the quick tries.
    assert_eq!(
        *told.lock().unwrap(),
        [("starting".to_string(), 0), ("crashed".to_string(), 1)]
    );

    // A quit doesn't wait for the pause.
    tokio::time::sleep(Duration::from_secs(60)).await;
    let asked = tokio::time::Instant::now();
    h.request_shutdown();
    h.wait_for_done().await;
    assert!(asked.elapsed() < Duration::from_secs(1));
}

/// EN-89: an engine that died right after the window had connected was
/// started again without end, always as "the first time".
#[tokio::test]
async fn an_engine_that_dies_after_each_connect_is_counted() {
    let dir = scratch();
    let port = Arc::new(Port::open().await);
    let tries = Arc::new(AtomicUsize::new(0));
    let (start, count) = (port.clone(), tries.clone());
    let (_h, told) = host(
        &dir,
        Arc::new(move |dir| {
            count.fetch_add(1, Ordering::SeqCst);
            Ok(start.engine(dir, "0.3", true))
        }),
    );
    let crashes = || -> Vec<u64> {
        let told = told.lock().unwrap();
        told.iter()
            .filter(|(s, _)| s == "crashed")
            .map(|(_, n)| *n)
            .collect()
    };
    until("the fourth crash", || crashes().len() >= 4).await;
    assert_eq!(crashes(), [1, 2, 3, 4]);
    // Now with a pause: not twice a second for ever.
    let before = tries.load(Ordering::SeqCst);
    tokio::time::sleep(Duration::from_secs(3)).await;
    assert_eq!(tries.load(Ordering::SeqCst), before);
}

/// EN-88: only quitting the app helped with an engine that hangs.
#[tokio::test]
async fn the_button_replaces_an_engine_that_does_not_answer() {
    let dir = scratch();
    let port = Arc::new(Port::open().await);
    let start = port.clone();
    let (h, told) = host(&dir, Arc::new(move |dir| Ok(start.engine(dir, "60", true))));
    until("connected", || connected(&h)).await;
    let first = h.child_pid().unwrap();

    h.start_again();
    until("a second engine", || {
        h.child_pid().is_some_and(|pid| pid != first)
    })
    .await;
    until("connected again", || connected(&h)).await;
    assert!(!pid_is_alive(first));
    let states: Vec<String> = told
        .lock()
        .unwrap()
        .iter()
        .map(|(s, _)| s.clone())
        .collect();
    assert!(states.starts_with(&["starting", "connected", "starting"].map(String::from)));
    assert!(!states.contains(&"crashed".to_string()), "{states:?}");
}

/// TD-5605: the button in a second copy of the app stopped the engine of the
/// first, and the agents at work in it. The window is told, and has none.
#[tokio::test]
async fn the_button_leaves_another_windows_engine_alone() {
    let dir = scratch();
    let port = Arc::new(Port::open().await);
    let mut old = port.engine(&dir, "60", false);
    let start = port.clone();
    let (h, _) = host(&dir, Arc::new(move |dir| Ok(start.engine(dir, "60", true))));
    until("attached", || connected(&h)).await;
    assert_eq!(h.child_pid(), None);
    let shared = |h: &DaemonHandle| h.said.lock().unwrap()["shared"].clone();

    h.start_again();
    tokio::time::sleep(Duration::from_secs(1)).await;
    assert!(old.try_wait().unwrap().is_none(), "it was stopped");
    assert!(!port.heard("shutdown"));
    assert!(connected(&h));
    until("the window is told", || shared(&h) == true).await;

    // Once it has ended, this window starts one of its own.
    old.kill().await.unwrap();
    until("one of its own", || h.child_pid().is_some()).await;
    until("connected", || connected(&h)).await;
    until("the window is told", || shared(&h) == false).await;
}

/// TD-5605: a quit was heard only when the start had ended, half a minute
/// later; the app left after ten seconds, and the engine went on starting.
#[tokio::test]
async fn a_quit_is_heard_while_the_engine_starts() {
    let dir = scratch();
    let spawned = Arc::new(AtomicU32::new(0));
    let pid = spawned.clone();
    let (h, told) = host(
        &dir,
        Arc::new(move |_| {
            let child = Command::new("sleep")
                .arg("60")
                .process_group(0)
                .kill_on_drop(true)
                .spawn()
                .unwrap();
            pid.store(child.id().unwrap(), Ordering::SeqCst);
            Ok(child)
        }),
    );
    until("a start", || spawned.load(Ordering::SeqCst) != 0).await;
    tokio::time::sleep(Duration::from_millis(300)).await;

    let asked = Instant::now();
    h.request_shutdown();
    tokio::time::timeout(Duration::from_secs(4), h.wait_for_done())
        .await
        .expect("the quit was not heard");
    println!("a quit while it starts took {:?}", asked.elapsed());
    assert!(!pid_is_alive(spawned.load(Ordering::SeqCst)));
    let told = told.lock().unwrap();
    assert!(
        !told.iter().any(|(state, _)| state == "crashed"),
        "{told:?}"
    );
}

/// A start that came to nothing was killed at once, and the packaged engine
/// left what it had unpacked: 90 MB for each try.
#[tokio::test]
async fn an_engine_that_failed_to_start_may_clean_up() {
    let dir = scratch();
    let mut child = Command::new("sh")
        .args([
            "-c",
            "trap 'echo > cleaned; exit' TERM; echo > ready; while :; do sleep 0.05; done",
        ])
        .current_dir(&dir)
        .process_group(0)
        .kill_on_drop(true)
        .spawn()
        .unwrap();
    until("the trap is set", || dir.join("ready").exists()).await;
    let pid = child.id().unwrap();
    super::reap_tree(&mut child, pid).await;
    assert!(dir.join("cleaned").exists());
}
