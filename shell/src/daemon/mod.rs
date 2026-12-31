//! Daemon supervision (TD-1002).
//!
//! The Tauri host spawns the `tstd` Python daemon on launch, discovers it
//! through its port file (`{port, token, pid}`), completes a WebSocket
//! `hello` handshake, watches for crash, and starts it again ([`again`]).
//! The matching side of each contract lives in `core/tstd`:
//!
//! - port file: `core/tstd/ws.py` (`create_port_file_path`, `write_port_file`)
//! - handshake + shutdown messages: `core/tstd/protocol.py`
//! - orphan watchdog: `core/tstd/daemon.py` (`--parent-pid`)
//! - coworker flag: `{data_dir}/coworker.yaml` (TD-2902)
//!
//! Quit does not touch an engine that another window started (TD-5583). Its own
//! gets `shutdown`: the host holds that socket until the daemon closes it or
//! the grace expires, and waits until the process-group leader is reaped.
//! SIGKILL is only that grace fallback. An in-app quit's `RunEvent::Exit`
//! does not kill a leader that has already exited, and waits out the
//! remaining grace instead of killing early. A system quit (Dock,
//! AppleScript, logout) has no `ExitRequested`; that path sends the same
//! frame on the main thread inside a 3 second budget shared with the
//! embeddings sidecar.
//! Close hides the window and leaves the host (and `tstd`) running when
//! coworker mode is on. Spawn always passes `--parent-pid`: close does
//! not kill the host, so the watchdog stays quiet. When the host crashed, an
//! engine started with `--outlive` ends its open turns first; the next window
//! finds it and takes over ([`keeper`], TD-5603), or puts its own engine in
//! the place of one of another version ([`replace`]).
//!
//! PyInstaller's `--onefile` sidecar (TD-1301) is a bootloader that spawns
//! the real daemon as a child. Port-file matching and group-kill live in
//! [`daemon_pid`] (TD-1304).

pub(crate) mod again;
pub mod close_hint;
pub mod coworker;
mod daemon_pid;
pub mod embeddings;
mod engine_copy;
#[cfg(all(test, unix))]
pub(crate) mod fake_sidecar;
mod keeper;
pub(crate) mod log_files;
mod replace;
mod shutdown;
#[cfg(all(test, unix))]
pub(crate) mod stand_in;
mod start;
mod system_exit;
mod working;
pub(crate) use working::AtStake;

use std::future::Future;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, AtomicI32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use futures_util::{SinkExt, StreamExt};
use serde::Deserialize;
use tauri::AppHandle;
use tokio::sync::{watch, Notify};
use tokio_tungstenite::tungstenite::Message;

use keeper::Keeper;

pub use close_hint::{take_first_close_hint, CLOSE_HINT_BODY, CLOSE_HINT_EVENT, CLOSE_HINT_TITLE};
pub use coworker::{
    load_coworker, parent_pid_argv, should_spawn_new_daemon, window_close_action, CloseAction,
    LifecycleEvent,
};
pub use daemon_pid::{
    kill_spawned_group, pid_is_alive, pid_may_be_alive, port_file_belongs_to_spawn,
};
pub(crate) use system_exit::on_host_exit;

/// Protocol version advertised in the `hello` handshake.
pub const PROTOCOL_VERSION: u32 = 1;
/// Quick restarts after a crash; from then on with a growing pause ([`again`]).
pub const MAX_RESTARTS: u32 = 3;
/// How long the host waits for a port file from a daemon that never beats.
const PORT_FILE_TIMEOUT: Duration = Duration::from_secs(30);
/// While the daemon's start heartbeat (`starting.json`) stays fresh, the host
/// keeps waiting up to this ceiling (the 0.5.4 start-up fix): a long-used
/// install is slow, not dead.
const PORT_FILE_CEILING: Duration = Duration::from_secs(300);
/// A heartbeat older than this is a daemon that stopped making progress.
const HEARTBEAT_STALE: Duration = Duration::from_secs(15);
/// A start count that has not moved for this long is a hang (the audit of
/// 0.5.8), before the port opens or while chats revive after it.
const PROGRESS_STALL: Duration = Duration::from_secs(30);
/// How long the host waits for a `hello_ack` before declaring the daemon bad.
const HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(10);
/// How long the host waits after sending `shutdown` before sending SIGKILL.
const SHUTDOWN_GRACE: Duration = shutdown::SHUTDOWN_GRACE;

type ClientWs =
    tokio_tungstenite::WebSocketStream<tokio_tungstenite::MaybeTlsStream<tokio::net::TcpStream>>;

/// Live connection details the rest of the app can read (TD-1003).
#[derive(Debug, Clone)]
pub struct ConnInfo {
    pub port: u16,
    pub token: String,
    /// What `hello_ack` said. `None`: an engine from before TD-5603, which
    /// can't stop a turn between two steps and go on with it later.
    pub engine_version: Option<String>,
}

/// High-level lifecycle state, surfaced to the UI as `daemon-status`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DaemonStatus {
    Starting,
    Connected { port: u16 },
    Crashed { restart: u32 },
    Stopping,
    Stopped,
}

impl DaemonStatus {
    fn state_str(self) -> &'static str {
        match self {
            Self::Starting => "starting",
            Self::Connected { .. } => "connected",
            Self::Crashed { .. } => "crashed",
            Self::Stopping => "stopping",
            Self::Stopped => "stopped",
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
pub struct PortFile {
    pub port: u16,
    pub token: String,
    #[serde(default)]
    pub pid: u32,
    /// The engine goes on when its window is gone (`--outlive`, TD-5603).
    #[serde(default)]
    pub outlive: bool,
    /// Not in the file: what the engine's `hello_ack` said.
    #[serde(skip)]
    pub engine_version: Option<String>,
}

/// Hands a status to the windows; the tests keep a list instead.
type Tell = Arc<dyn Fn(&serde_json::Value) + Send + Sync>;
type Spawn = Arc<dyn Fn(&Path) -> Result<tokio::process::Child, String> + Send + Sync>;

/// Handle the rest of the app uses to read status and request shutdown.
/// Every field is copyable/`Clone`, and the supervision task is the owner.
#[derive(Clone)]
pub struct DaemonHandle {
    tell: Tell,
    /// The last thing told ([`again::daemon_status`]).
    said: Arc<Mutex<serde_json::Value>>,
    spawn: Spawn,
    data_dir: PathBuf,
    status_tx: watch::Sender<DaemonStatus>,
    status_rx: watch::Receiver<DaemonStatus>,
    shutdown: Arc<AtomicBool>,
    shutdown_notify: Arc<Notify>,
    /// The person asked for a new start ([`DaemonHandle::start_again`]).
    again: Arc<Notify>,
    /// The engine did not know `--outlive`: it is started without from then on.
    outlive_refused: Arc<AtomicBool>,
    /// The person ends everything ([`Self::stop_everything`]).
    stop_work: Arc<AtomicBool>,
    /// A starting engine can't be told to give up, as on Windows.
    starts_cannot_be_dropped: bool,
    /// Set on the first [`Self::request_shutdown`]. Distinguishes an
    /// in-app quit (wait out [`SHUTDOWN_GRACE`]) from a system quit.
    shutdown_started: Arc<Mutex<Option<Instant>>>,
    /// System quit owns the shutdown write. The supervisor must not
    /// send a second frame on the same socket.
    system_exit: Arc<AtomicBool>,
    conn: Arc<Mutex<Option<ConnInfo>>>,
    /// The engine this host started or took over. Empty for one it only
    /// attached to: that belongs to another window, and leaving must not end it
    /// (TD-5583).
    child_pid: Arc<AtomicI32>,
    exit_socket: Arc<system_exit::ExitSocketSlot>,
    finished: Arc<AtomicBool>,
    done: Arc<Notify>,
}

impl DaemonHandle {
    /// Current status (last value of the watch channel).
    pub fn status(&self) -> DaemonStatus {
        *self.status_rx.borrow()
    }

    /// Latest live connection info, if the daemon is currently up.
    pub fn conn_info(&self) -> Option<ConnInfo> {
        self.conn.lock().unwrap().clone()
    }

    /// Ask the supervision loop to shut the daemon down cleanly.
    ///
    /// Does not clear [`Self::child_pid`]: `RunEvent::Exit` may fire
    /// immediately after this and still needs the group leader for
    /// [`best_effort_kill`]. The timestamp is stored first so that kill
    /// sees a quit in progress even if it runs before the flag.
    pub fn request_shutdown(&self) {
        {
            let mut started = self.shutdown_started.lock().unwrap();
            if started.is_none() {
                *started = Some(Instant::now());
            }
        }
        self.shutdown.store(true, Ordering::SeqCst);
        self.shutdown_notify.notify_waiters();
        self.set_status(DaemonStatus::Stopping);
    }

    /// The same, and the open turns end for good: without it they go on after
    /// the next start (TD-5603).
    pub fn stop_everything(&self) {
        self.stop_work.store(true, Ordering::SeqCst);
        self.request_shutdown();
    }

    /// Whether a quit lets an engine finish its start, and only then stops it.
    ///
    /// "Stop everything" does: the turns that were open when the last engine
    /// ended are on the disk, and the next engine goes on with them unless one
    /// is told not to. With none there, one is started for it.
    fn quit_finishes_a_start(&self) -> bool {
        self.stop_work.load(Ordering::SeqCst) || self.starts_cannot_be_dropped
    }

    /// Whether a quit now takes as long as a start of the engine.
    pub(crate) fn quit_waits_for_a_start(&self) -> bool {
        self.conn_info().is_none() && self.quit_finishes_a_start()
    }

    /// System quit, which never called [`Self::request_shutdown`].
    ///
    /// Does not set [`Self::shutdown_started`]: that timestamp is how
    /// `RunEvent::Exit` tells an in-app quit from this path. Wakes the
    /// supervisor so it waits for the process instead of writing the
    /// socket the main thread is using.
    pub(crate) fn claim_system_exit(&self) {
        self.system_exit.store(true, Ordering::SeqCst);
        self.shutdown.store(true, Ordering::SeqCst);
        self.shutdown_notify.notify_waiters();
        self.set_status(DaemonStatus::Stopping);
    }

    /// PID of the live daemon child, if known (for the `Exit` backstop).
    pub(crate) fn child_pid(&self) -> Option<u32> {
        let pid = self.child_pid.load(Ordering::Relaxed);
        (pid > 0).then_some(pid as u32)
    }

    fn set_status(&self, s: DaemonStatus) {
        let _ = self.status_tx.send(s);
    }

    fn set_conn(&self, c: Option<ConnInfo>) {
        *self.conn.lock().unwrap() = c;
    }

    /// Resolves when the supervision loop has reaped the leader (or given
    /// up). A notify that landed before this is polled still resolves:
    /// `notify_waiters` does not store a permit.
    pub async fn wait_for_done(&self) {
        let notified = self.done.notified();
        tokio::pin!(notified);
        if self.finished.load(Ordering::SeqCst) || notified.as_mut().enable() {
            return;
        }
        if self.finished.load(Ordering::SeqCst) {
            return;
        }
        notified.as_mut().await;
    }
}

fn mark_done(h: &DaemonHandle) {
    h.finished.store(true, Ordering::SeqCst);
    h.done.notify_waiters();
}

/// Spawn the supervision loop for the given app handle and data dir.
pub fn start(app: AppHandle, data_dir: PathBuf) -> DaemonHandle {
    coworker::ensure_coworker_file(&data_dir);
    let handle = outliving_handle(again::tell_windows(app), data_dir, spawn_engine);
    let loop_handle = handle.clone();
    tauri::async_runtime::spawn(async move {
        run_supervision(loop_handle).await;
    });
    handle
}

/// A handle whose engine is started with `--outlive`, until one turns out not
/// to know it. *spawn* is told which.
fn outliving_handle(
    tell: Tell,
    data_dir: PathBuf,
    spawn: impl Fn(&Path, bool) -> Result<tokio::process::Child, String> + Send + Sync + 'static,
) -> DaemonHandle {
    let refused = Arc::new(AtomicBool::new(false));
    let seen = refused.clone();
    let spawn = move |dir: &Path| spawn(dir, !seen.load(Ordering::SeqCst));
    DaemonHandle {
        outlive_refused: refused,
        ..new_handle(tell, Arc::new(spawn), data_dir)
    }
}

fn new_handle(tell: Tell, spawn: Spawn, data_dir: PathBuf) -> DaemonHandle {
    let (status_tx, status_rx) = watch::channel(DaemonStatus::Starting);
    DaemonHandle {
        tell,
        said: Arc::new(Mutex::new(status_of(
            "starting",
            None,
            0,
            DaemonStatus::Starting,
        ))),
        spawn,
        data_dir,
        status_tx,
        status_rx,
        shutdown: Arc::new(AtomicBool::new(false)),
        shutdown_notify: Arc::new(Notify::new()),
        again: Arc::new(Notify::new()),
        outlive_refused: Arc::new(AtomicBool::new(false)),
        stop_work: Arc::new(AtomicBool::new(false)),
        // It has no signal that a starting engine hears, and killing it leaves
        // what it unpacked. Left alone it would go on without a window, with
        // the turns that were open when it last ended (TD-5603).
        starts_cannot_be_dropped: cfg!(windows),
        shutdown_started: Arc::new(Mutex::new(None)),
        system_exit: Arc::new(AtomicBool::new(false)),
        conn: Arc::new(Mutex::new(None)),
        child_pid: Arc::new(AtomicI32::new(-1)),
        exit_socket: Arc::new(system_exit::ExitSocketSlot::new()),
        finished: Arc::new(AtomicBool::new(false)),
        done: Arc::new(Notify::new()),
    }
}

/// Default platform data directory, matching `core/tstd/logging.user_data_dir`.
///
/// Linux / BSD use the XDG leaf `tst-desk`. macOS and Windows use the
/// Tauri identifier. A host that joined the identifier on Linux split
/// GUI state from `tst run` / `tstd`.
pub fn data_dir() -> PathBuf {
    let base = dirs::data_dir().unwrap_or_else(|| PathBuf::from("."));
    resolve_data_dir(&base)
}

#[cfg(any(
    target_os = "linux",
    target_os = "freebsd",
    target_os = "netbsd",
    target_os = "openbsd"
))]
const DATA_DIR_NAME: &str = "tst-desk";
#[cfg(not(any(
    target_os = "linux",
    target_os = "freebsd",
    target_os = "netbsd",
    target_os = "openbsd"
)))]
const DATA_DIR_NAME: &str = "com.thatsimpletech.tstdesk";

#[cfg(any(
    target_os = "linux",
    target_os = "freebsd",
    target_os = "netbsd",
    target_os = "openbsd"
))]
const LINUX_LEGACY_DATA_DIR_NAME: &str = "com.thatsimpletech.tstdesk";

/// Resolve the product data dir under *base*. Linux renames the reverse-DNS
/// leftover once when `tst-desk` is absent.
pub(crate) fn resolve_data_dir(base: &Path) -> PathBuf {
    let canonical = base.join(DATA_DIR_NAME);
    #[cfg(any(
        target_os = "linux",
        target_os = "freebsd",
        target_os = "netbsd",
        target_os = "openbsd"
    ))]
    {
        migrate_linux_data_dir(base, &canonical)
    }
    #[cfg(not(any(
        target_os = "linux",
        target_os = "freebsd",
        target_os = "netbsd",
        target_os = "openbsd"
    )))]
    {
        canonical
    }
}

#[cfg(any(
    target_os = "linux",
    target_os = "freebsd",
    target_os = "netbsd",
    target_os = "openbsd"
))]
fn migrate_linux_data_dir(base: &Path, canonical: &Path) -> PathBuf {
    let legacy = base.join(LINUX_LEGACY_DATA_DIR_NAME);
    if canonical.exists() || !legacy.exists() {
        return canonical.to_path_buf();
    }
    match std::fs::rename(&legacy, canonical) {
        Ok(()) => canonical.to_path_buf(),
        Err(_) => legacy,
    }
}

/// Continuous spawn → connect → watch → restart loop, until asked to stop.
async fn run_supervision(h: DaemonHandle) {
    let mut restart: u32 = 0;
    // Stalls while starting, counted apart from crashes: a connect resets the
    // crash count, and a stall happens after the connect (TD-5383 review).
    // After MAX_RESTARTS stalls in a row the host stops judging the start
    // and leaves the daemon running rather than kill it for ever.
    let mut stalls: u32 = 0;
    // Taken from a window that is gone, for the engine it left (TD-5603).
    let mut inherited: Option<Keeper> = None;
    loop {
        // Ask to stop may already be set before this loop body runs. One that
        // a crashed window left is stopped all the same, and with "Stop
        // everything" an engine has to hear that nothing goes on later.
        if h.shutdown.load(Ordering::SeqCst)
            && !h.stop_work.load(Ordering::SeqCst)
            && live_port_file(&h.data_dir).is_none()
        {
            break;
        }

        if inherited.is_none() {
            emit(&h, "starting", None, restart);
        }

        let asked = h.clone();
        let spawn = move |dir: &Path| match asked.shutdown.load(Ordering::SeqCst) {
            true if !asked.stop_work.load(Ordering::SeqCst) => Err(QUIT_WHILE_STARTING.into()),
            _ => (asked.spawn)(dir),
        };
        let acquired = acquire_daemon_with(&h.data_dir, spawn, h.asked_to_drop_a_start()).await;
        let (mut watch, mut ws, port_file, mut pid) = match acquired {
            Ok(acquired) => acquired,
            Err(why)
                if why == start::REFUSED_AN_OPTION
                    && !h.outlive_refused.swap(true, Ordering::SeqCst) =>
            {
                log::info!("{why}; starting it without --outlive");
                continue;
            }
            Err(why) if h.shutdown.load(Ordering::SeqCst) => {
                log::info!("{why}");
                break;
            }
            Err(e) => {
                log::error!("{e}");
                again::pause(&h, &mut restart).await;
                continue;
            }
        };
        let engine = ConnInfo {
            port: port_file.port,
            token: port_file.token,
            engine_version: port_file.engine_version,
        };
        let version = engine.engine_version.as_deref();
        log::info!(
            "connected to tstd (pid {pid}, port {}, version {})",
            engine.port,
            version.unwrap_or("not named")
        );
        let spawned = matches!(watch, ChildWatch::Spawned { .. });
        let other_version = !spawned && version != Some(replace::VERSION);
        let left_behind =
            (port_file.outlive || other_version) && !spawned && replace::nobody_has_it(pid).await;
        let mut keeper = inherited.take().filter(|_| spawned || port_file.outlive);
        if keeper.is_none() && (spawned || (port_file.outlive && left_behind)) {
            keeper = Keeper::take(&h.data_dir);
        }
        if keeper.is_some() && !spawned {
            pid = daemon_pid::leader_of(pid);
            log::info!("tstd (pid {pid}) outlived its window; looking after it from here");
            watch = ChildWatch::TakenOver;
        }
        let ours = !matches!(watch, ChildWatch::Attached);
        // An engine of another version makes room for this app's own, unless
        // a living window has it: that one would start it again.
        let gives_way = other_version && (ours || (left_behind && !port_file.outlive));
        h.child_pid
            .store(if ours { pid as i32 } else { -1 }, Ordering::Relaxed);
        // Dup of the live socket. System quit writes the shutdown frame
        // on it from the main thread; this task keeps `ws`.
        let dup = ours.then(|| system_exit::duplicate_client_socket(&ws));
        h.exit_socket.store(dup.flatten());

        // Success: the daemon is up and we are connected.
        let connected = tokio::time::Instant::now();
        if !h.data_dir.join("starting.json").exists() {
            stalls = 0;
        }
        h.set_conn(Some(engine.clone()));
        h.set_status(DaemonStatus::Connected { port: engine.port });
        emit(&h, "connected", Some(engine.port), restart);
        // Cleared when the daemon closes the socket while still running.
        // Quit then asks with SIGTERM instead of a frame nobody reads.
        let mut socket_open = true;

        // Supervise: the listener exits, or a shutdown request from the host.
        // Judged only for a daemon this host spawned (TD-5383 review).
        let judge_start = spawned && stalls < MAX_RESTARTS;
        // Set once this start completes: the stall budget is then fresh again.
        let started = AtomicBool::new(false);
        tokio::select! {
            () = watch.wait_exit(pid) => {
                log::info!("daemon exited under supervision (pid {pid})");
                h.exit_socket.store(None);
                if h.shutdown.load(Ordering::SeqCst) {
                    // Quit won the race with a clean leader exit. A group
                    // kill here reaps a grandchild that is still flushing.
                    finish_stopped(&h);
                    return;
                }
                // Bootloader may have exited while the grandchild still
                // listens — reap the group before we spawn another.
                if ours {
                    daemon_pid::kill_spawned_group(pid);
                }
            }
            () = h.asked_to_stop() => {
                // "Stop everything" also ends one that nobody else looks after.
                let everything = h.stop_work.load(Ordering::SeqCst);
                if !ours && everything && replace::nobody_has_it(pid).await {
                    pid = daemon_pid::leader_of(pid);
                    watch = ChildWatch::TakenOver;
                }
                if matches!(watch, ChildWatch::Attached) {
                    // Another window's engine, and maybe its agents at work.
                    log::info!("leaving tstd (pid {pid}) to the window that started it");
                    let _ = tokio::time::timeout(Duration::from_secs(1), ws.close(None)).await;
                    finish_stopped(&h);
                    return;
                }
                if h.system_exit.load(Ordering::SeqCst) {
                    // The main thread is writing the shutdown frame on the
                    // duplicated fd. A second write here interleaves masks.
                    watch.wait_exit(pid).await;
                    finish_stopped(&h);
                    return;
                }
                h.set_status(DaemonStatus::Stopping);
                emit(&h, "stopping", None, 0);
                graceful_shutdown(&h, socket_open.then_some(ws), &mut watch, pid).await;
                finish_stopped(&h);
                return;
            }
            // Not another window's engine: its agents may be at work, and that
            // window has the button too (TD-5605).
            () = h.again.notified(), if ours => {
                // The window heard nothing from it for a while and the person
                // pressed the button (EN-88). It gets the usual time to stop.
                emit(&h, "starting", None, 0);
                h.set_conn(None);
                graceful_shutdown(&h, socket_open.then_some(ws), &mut watch, pid).await;
                h.exit_socket.store(None);
                restart = 0;
                stalls = 0;
                continue;
            }
            () = replace::gives_way(engine.clone()), if gives_way => {
                log::info!(
                    "tstd (pid {pid}) is of version {}, this app of {}; replacing it",
                    version.unwrap_or("not named"),
                    replace::VERSION
                );
                emit(&h, "starting", None, 0);
                h.set_conn(None);
                pid = daemon_pid::leader_of(pid);
                watch = ChildWatch::TakenOver;
                graceful_shutdown(&h, socket_open.then_some(ws), &mut watch, pid).await;
                h.exit_socket.store(None);
                restart = 0;
                stalls = 0;
                continue;
            }
            // The window that had this engine crashed. The same way as at the
            // start of this one, so the windows here notice nothing of it.
            keeper = Keeper::inherit(&h.data_dir), if !ours && port_file.outlive => {
                inherited = Some(keeper);
                continue;
            }
            never = async {
                // For the moment in which another window still holds it.
                keeper = Some(Keeper::insist(&h.data_dir).await);
                std::future::pending::<std::convert::Infallible>().await
            }, if spawned && keeper.is_none() => match never {},
            count = async {
                // Only a daemon this host spawned is judged; one it attached
                // to is never stopped by it.
                if judge_start {
                    start_stalls(&h.data_dir, pid, &started).await
                } else {
                    std::future::pending::<u64>().await
                }
            } => {
                // The audit of 0.5.8: a daemon that hangs while it starts
                // was never noticed. It is asked to stop, then stopped, and
                // waited for, so the next one finds the data folder free.
                stalls += 1;
                log::error!(
                    "tstd stopped making progress while starting (count {count} for {}s); restarting ({stalls} of {MAX_RESTARTS})",
                    PROGRESS_STALL.as_secs()
                );
                graceful_shutdown(&h, socket_open.then_some(ws), &mut watch, pid).await;
                h.exit_socket.store(None);
                if stalls >= MAX_RESTARTS {
                    log::error!("tstd stalled {stalls} times while starting; it is left to run unjudged next time");
                }
                emit(&h, "crashed", None, stalls);
                tokio::time::sleep(again::crash_backoff(stalls)).await;
                continue;
            }
            never = async {
                shutdown::read_until_closed(&mut ws).await;
                socket_open = false;
                // The dup is dead too: system quit falls back to SIGTERM.
                h.exit_socket.store(None);
                log::info!("tstd closed the supervision socket (pid {pid})");
                std::future::pending::<std::convert::Infallible>().await
            } => match never {},
        }

        // Another window may start an engine while this one pauses.
        drop(keeper);
        if started.load(Ordering::SeqCst) {
            stalls = 0;
        }
        // The child exited. If the host is quitting we are done already;
        // otherwise it crashed and we start it again.
        h.child_pid.store(-1, Ordering::Relaxed);
        if connected.elapsed() >= again::LIVED {
            restart = 0;
        }
        again::pause(&h, &mut restart).await;
    }

    h.exit_socket.store(None);
    h.set_conn(None);
    h.child_pid.store(-1, Ordering::Relaxed);
    h.set_status(DaemonStatus::Stopped);
    mark_done(&h);
}

fn finish_stopped(h: &DaemonHandle) {
    h.exit_socket.store(None);
    h.set_conn(None);
    h.child_pid.store(-1, Ordering::Relaxed);
    h.set_status(DaemonStatus::Stopped);
    emit(h, "stopped", None, 0);
    mark_done(h);
}

/// Resolve the `tstd` command.
///
/// Dev (`dev_overrides`): `$TSTD_PATH`, then the core venv / `uv run`.
/// Release: the bundled sidecar (TD-1301), then `tstd` on PATH. `$TSTD_PATH`
/// is ignored — a release binary must not run whatever the environment
/// names (TD-4809). Dev never falls through to the sidecar so `tauri
/// dev` keeps tracking the checkout rather than latching onto a stale
/// packaged binary once externalBin ships one next to the dev executable.
fn resolve_command() -> Result<Vec<String>, String> {
    let env = |name: &str| std::env::var(name).ok().filter(|v| !v.trim().is_empty());
    let which = |name: &str| which::which(name).ok();
    resolve_with(env, which, bundled_sidecar, cfg!(debug_assertions))
}

/// The PyInstaller-built daemon shipped inside the app bundle (TD-1301).
/// Tauri copies `externalBin` entries next to the app executable under
/// their plain name, so the lookup is an exe-sibling `tstd`.
fn bundled_sidecar() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let candidate = exe
        .parent()?
        .join(format!("tstd{}", std::env::consts::EXE_SUFFIX));
    candidate.is_file().then_some(candidate)
}

/// `dev_overrides` mirrors `cfg!(debug_assertions)` at the real call site
/// and is a plain argument so tests can exercise release semantics from
/// the debug toolchain. Dev-only resolution (`$TSTD_PATH`, the core venv,
/// `uv run`) is additionally compiled out of release builds.
fn resolve_with(
    env: impl Fn(&str) -> Option<String>,
    which: impl Fn(&str) -> Option<PathBuf>,
    sidecar: impl Fn() -> Option<PathBuf>,
    dev_overrides: bool,
) -> Result<Vec<String>, String> {
    if dev_overrides {
        if let Some(p) = env("TSTD_PATH") {
            return Ok(vec![p]);
        }
        #[cfg(debug_assertions)]
        {
            // Dev fallback: the core workspace's own venv. Prefer the
            // shebang script over `uv run` so we skip a wrapper, but
            // TD-1304 accepts a descendant either way (the packaged
            // onefile sidecar is one). This arm always resolves, so dev
            // never falls through to the sidecar or PATH.
            let core = Path::new(env!("CARGO_MANIFEST_DIR"))
                .parent()
                .unwrap()
                .join("core");
            let venv_tstd = core.join(".venv").join("bin").join("tstd");
            if venv_tstd.exists() {
                return Ok(vec![venv_tstd.display().to_string()]);
            }
            return Ok(vec![
                "uv".into(),
                "run".into(),
                "-q".into(),
                "--directory".into(),
                core.display().to_string(),
                "tstd".into(),
            ]);
        }
    }
    if let Some(p) = sidecar() {
        return Ok(vec![p.display().to_string()]);
    }
    if let Some(p) = which("tstd") {
        return Ok(vec![p.display().to_string()]);
    }
    Err("tstd not found; the bundled daemon is missing and nothing named tstd is on PATH".into())
}

/// How the host is watching a live `tstd`: a child it spawned, a
/// leftover listener it attached to (TD-2902), or one that it looks after
/// since the window that had it is gone (TD-5603).
enum ChildWatch {
    Spawned { child: Box<tokio::process::Child> },
    Attached,
    TakenOver,
}

impl ChildWatch {
    async fn wait_exit(&mut self, pid: u32) {
        match self {
            Self::Spawned { child } => {
                let _ = child.wait().await;
            }
            Self::Attached | Self::TakenOver => wait_pid_gone(pid).await,
        }
    }
}

const QUIT_WHILE_STARTING: &str = "the app was quit while tstd was starting";

/// Attach when `port.json` names a live listener; otherwise spawn. *stop*
/// resolves when the person quits, and ends the start (TD-5605). It does not
/// end the greeting: that engine may be one that a crashed window left at its
/// work, and only an engine that answered can be stopped (TD-5603).
async fn acquire_daemon_with(
    data_dir: &Path,
    spawn: impl FnOnce(&Path) -> Result<tokio::process::Child, String>,
    stop: impl Future<Output = ()>,
) -> Result<(ChildWatch, ClientWs, PortFile, u32), String> {
    if let Some(mut pf) = live_port_file(data_dir) {
        log::info!(
            "tstd already running at port {} (pid {}); attaching",
            pf.port,
            pf.pid
        );
        let pid = pf.pid;
        match greet(pf.port, &pf.token).await {
            Ok((ws, version)) => {
                pf.engine_version = version;
                return Ok((ChildWatch::Attached, ws, pf, pid));
            }
            // A crash leaves the file, and its pid can belong to some other
            // program by now. If it is a daemon after all, ours cannot have
            // the folder, and start_or_join keeps trying that one (TD-5510).
            Err(e) => log::warn!("pid {pid} did not answer as tstd ({e}); starting one"),
        }
    }

    start_or_join(data_dir, spawn(data_dir)?, stop).await
}

/// Connect to *child* once it listens, or to another window's daemon when
/// that one has the data folder (TD-5510).
async fn start_or_join(
    data_dir: &Path,
    mut child: tokio::process::Child,
    stop: impl Future<Output = ()>,
) -> Result<(ChildWatch, ClientWs, PortFile, u32), String> {
    let Some(pid) = child.id() else {
        log::warn!("daemon exited before handing over its pid");
        let _ = child.wait().await;
        return Err("daemon exited before handing over its pid".into());
    };
    log::info!("spawned tstd (pid {pid})");
    tokio::pin!(stop);
    let connect = |pf: PortFile| async move { greet(pf.port, &pf.token).await };
    let start = tokio::select! {
        start = start::wait_for_daemon(data_dir, pid, PORT_FILE_TIMEOUT, connect) => start,
        why = start::ended(data_dir, &mut child) => Err(why),
        () = &mut stop => Err(QUIT_WHILE_STARTING.into()),
    };
    let mut port_file = match start {
        Ok(start::Start::Ours(pf)) => pf,
        Ok(start::Start::Another(mut pf, (ws, version))) => {
            log::info!(
                "another window's tstd (pid {}) has the data folder; attached",
                pf.pid
            );
            // Ours stops waiting for the folder after LOCK_WAIT_SECONDS
            // (core/tstd/data_dir_lock.py). A kill would leave the files
            // that the packaged daemon unpacked, about 90 MB each time.
            tokio::spawn(async move {
                let _ = child.wait().await;
                log::info!("the tstd that did not get the data folder has quit (pid {pid})");
            });
            let pid = pf.pid;
            pf.engine_version = version;
            return Ok((ChildWatch::Attached, ws, pf, pid));
        }
        Err(e) => {
            reap_tree(&mut child, pid).await;
            return Err(e);
        }
    };
    let ws = match greet(port_file.port, &port_file.token).await {
        Ok((ws, version)) => {
            port_file.engine_version = version;
            ws
        }
        Err(e) => {
            reap_tree(&mut child, pid).await;
            return Err(e);
        }
    };
    Ok((
        ChildWatch::Spawned {
            child: Box::new(child),
        },
        ws,
        port_file,
        pid,
    ))
}

/// `port.json` when it names a live process. Handshake is the attach
/// proof; this only decides "do not spawn a second tstd".
pub fn live_port_file(dir: &Path) -> Option<PortFile> {
    let raw = std::fs::read_to_string(dir.join("port.json")).ok()?;
    let pf: PortFile = serde_json::from_str(&raw).ok()?;
    if should_spawn_new_daemon(pf.pid, pid_is_alive(pf.pid)) {
        None
    } else {
        Some(pf)
    }
}

/// Looks for as long as the window is open. Windows can only be asked with a
/// program that lists its processes, so it is asked less often.
async fn wait_pid_gone(pid: u32) {
    let every = Duration::from_millis(if cfg!(windows) { 2000 } else { 250 });
    while pid_may_be_alive(pid) {
        tokio::time::sleep(every).await;
    }
}

/// Spawn the daemon child. `--parent-pid` is always the host pid
/// (TD-2903): close keeps this process alive; force-quit is the orphan
/// backstop. stderr goes to `logs/tstd.stderr.log` (TD-5021).
pub fn spawn_daemon(data_dir: &Path) -> Result<tokio::process::Child, String> {
    spawn_daemon_with(data_dir, &resolve_command()?)
}

fn path_text(path: &Path) -> String {
    path.display().to_string()
}

/// The engine of this window. With *outlive* it finishes its open turns when
/// the window is gone, and `port.json` says so (TD-5603).
fn spawn_engine(data_dir: &Path, outlive: bool) -> Result<tokio::process::Child, String> {
    let mut argv = resolve_command()?;
    if let Some(bundled) = bundled_sidecar().filter(|b| cfg!(windows) && argv == [path_text(b)]) {
        let copy = engine_copy::place(&bundled, data_dir, replace::VERSION);
        argv = vec![path_text(&copy)];
    }
    if outlive {
        argv.push("--outlive".into());
    }
    spawn_daemon_with(data_dir, &argv)
}

/// Same spawn with the command chosen by the caller instead of resolved
/// from the environment. Test seam (TD-4810): the onefile-shape test used
/// to point process-wide `TSTD_PATH` at its wrapper around the spawn,
/// which raced sibling tests' `spawn_daemon` under parallel threads.
pub fn spawn_daemon_with(
    data_dir: &Path,
    argv: &[String],
) -> Result<tokio::process::Child, String> {
    let mut cmd = tokio::process::Command::new(&argv[0]);
    cmd.args(&argv[1..])
        .arg("--data-dir")
        .arg(data_dir)
        .args(parent_pid_argv(std::process::id()))
        .arg("--log-level")
        .arg("INFO")
        .stdout(Stdio::null())
        .stderr(log_files::tstd_stderr(data_dir));
    #[cfg(target_os = "macos")]
    {
        cmd.env(
            crate::cu_agent::SOCK_ENV,
            crate::cu_agent::sock_path(data_dir),
        );
    }
    // TD-5427: Doctor says when the window was relaunched.
    crate::webview_watch::tell_daemon(&mut cmd);
    daemon_pid::apply_process_group(&mut cmd);
    cmd.spawn().map_err(|e| format!("spawn failed: {e}"))
}

/// Wait for a port file whose pid is the spawned child *or a descendant*.
///
/// Keying on the process tree matters after a crash: the previous daemon's
/// file lingers (SIGKILL leaves no clean removal), so mere existence may
/// point at a dead daemon. Exact equality is not enough — the packaged
/// onefile sidecar writes the grandchild's pid (TD-1304).
pub async fn wait_for_port_file(
    dir: &Path,
    pid: u32,
    timeout: Duration,
) -> Result<PortFile, String> {
    let path = dir.join("port.json");
    let started = tokio::time::Instant::now();
    let deadline = started + timeout;
    let mut progress = ProgressWatch::default();
    loop {
        if let Ok(raw) = tokio::fs::read_to_string(&path).await {
            if let Ok(pf) = serde_json::from_str::<PortFile>(&raw) {
                if port_file_belongs_to_spawn(pid, pf.pid) {
                    return Ok(pf);
                }
            }
        }
        let now = tokio::time::Instant::now();
        // A fresh beat whose count still moves: the daemon is working.
        let moving = progress.moving(heartbeat_progress(dir, pid).await, now);
        let beating = now - started < PORT_FILE_CEILING
            && moving
            && heartbeat_fresh(dir, pid, HEARTBEAT_STALE).await;
        if now >= deadline && !beating {
            return Err(format!(
                "timed out waiting for a port file belonging to pid {pid} (or a descendant) at {}",
                path.display()
            ));
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
}

/// The pid and start count in `starting.json`, whoever wrote it.
async fn read_beat(dir: &Path) -> Option<(u32, u64)> {
    let raw = tokio::fs::read_to_string(dir.join("starting.json")).await.ok()?;
    let beat = serde_json::from_str::<serde_json::Value>(&raw).ok()?;
    let pid = beat["pid"].as_u64().and_then(|p| u32::try_from(p).ok())?;
    Some((pid, beat["progress"].as_u64()?))
}

/// The start count in `starting.json`, when the daemon this host spawned wrote it.
pub async fn heartbeat_progress(dir: &Path, pid: u32) -> Option<u64> {
    let raw = tokio::fs::read_to_string(dir.join("starting.json")).await.ok()?;
    let beat = serde_json::from_str::<serde_json::Value>(&raw).ok()?;
    let beat_pid = beat["pid"].as_u64().and_then(|p| u32::try_from(p).ok())?;
    if !port_file_belongs_to_spawn(pid, beat_pid) {
        return None;
    }
    beat["progress"].as_u64()
}

/// When the start count last moved. A count that holds for `PROGRESS_STALL`
/// is a hang; a daemon too old to send one is judged by its beat alone.
#[derive(Default)]
struct ProgressWatch {
    last: Option<(u64, tokio::time::Instant)>,
}

impl ProgressWatch {
    fn moving(&mut self, seen: Option<u64>, now: tokio::time::Instant) -> bool {
        let Some(count) = seen else {
            return true;
        };
        match self.last {
            Some((prev, _)) if prev != count => self.last = Some((count, now)),
            None => self.last = Some((count, now)),
            _ => {}
        }
        self.last.is_some_and(|(_, since)| now - since < PROGRESS_STALL)
    }
}

/// Resolves when the daemon's start count stops moving for `PROGRESS_STALL`
/// while it still says it is starting; pending forever once it is done.
async fn start_stalls(dir: &Path, pid: u32, started: &AtomicBool) -> u64 {
    let mut progress = ProgressWatch::default();
    // The ancestry check runs a process listing on Windows: once per beat pid.
    let mut ours: Option<u32> = None;
    loop {
        tokio::time::sleep(Duration::from_secs(1)).await;
        let seen = match read_beat(dir).await {
            Some((beat_pid, count)) if ours == Some(beat_pid) => Some(count),
            Some((beat_pid, count)) if port_file_belongs_to_spawn(pid, beat_pid) => {
                ours = Some(beat_pid);
                Some(count)
            }
            _ => None,
        };
        let Some(count) = seen else {
            // No beat: every chat is revived, or an older daemon. Nothing to watch.
            if !dir.join("starting.json").exists() {
                started.store(true, Ordering::SeqCst);
                std::future::pending::<()>().await;
            }
            continue;
        };
        if !progress.moving(Some(count), tokio::time::Instant::now()) {
            return count;
        }
    }
}

/// Whether the daemon this host spawned wrote `starting.json` within *stale*.
pub async fn heartbeat_fresh(dir: &Path, pid: u32, stale: Duration) -> bool {
    let Ok(raw) = tokio::fs::read_to_string(dir.join("starting.json")).await else {
        return false;
    };
    let Ok(beat) = serde_json::from_str::<serde_json::Value>(&raw) else {
        return false;
    };
    let Some(beat_pid) = beat["pid"].as_u64().and_then(|p| u32::try_from(p).ok()) else {
        return false;
    };
    let Some(at) = beat["at"].as_f64() else {
        return false;
    };
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0);
    port_file_belongs_to_spawn(pid, beat_pid) && now - at <= stale.as_secs_f64()
}

/// Open a WebSocket to the daemon and complete the token handshake.
pub async fn connect_handshake(port: u16, token: &str) -> Result<ClientWs, String> {
    greet(port, token).await.map(|(ws, _)| ws)
}

/// The same, with the version that the engine names, if it does (TD-5603).
pub(crate) async fn greet(port: u16, token: &str) -> Result<(ClientWs, Option<String>), String> {
    let url = format!("ws://127.0.0.1:{port}");
    let (mut ws, _) = tokio_tungstenite::connect_async(url)
        .await
        .map_err(|e| format!("connect failed: {e}"))?;

    let hello = serde_json::json!({
        "type": "hello",
        "token": token,
        "version": PROTOCOL_VERSION,
    });
    ws.send(Message::Text(hello.to_string().into()))
        .await
        .map_err(|e| format!("send hello failed: {e}"))?;

    let ack = tokio::time::timeout(HANDSHAKE_TIMEOUT, ws.next())
        .await
        .map_err(|_| "timed out waiting for hello_ack".to_string())?
        .ok_or_else(|| "connection closed during handshake".to_string())?
        .map_err(|e| format!("read hello_ack failed: {e}"))?;

    match ack {
        Message::Text(text) => {
            let v: serde_json::Value = serde_json::from_str(text.as_str())
                .map_err(|e| format!("bad hello_ack json: {e}"))?;
            if v["type"] == "hello_ack" {
                Ok((ws, v["engine_version"].as_str().map(String::from)))
            } else {
                Err(format!("expected hello_ack, got {}", v["type"]))
            }
        }
        Message::Close(_) => Err("daemon closed during handshake".into()),
        other => Err(format!("unexpected handshake frame: {other:?}")),
    }
}

/// Send `shutdown`, wait until the leader is reaped, SIGKILL only at the grace.
async fn graceful_shutdown(
    h: &DaemonHandle,
    ws: Option<ClientWs>,
    watch: &mut ChildWatch,
    spawned_pid: u32,
) {
    h.set_status(DaemonStatus::Stopping);
    let stop_work = h.stop_work.load(Ordering::SeqCst);
    let frame = if stop_work {
        shutdown::STOP_WORK_FRAME
    } else {
        shutdown::SHUTDOWN_FRAME
    };
    let ws = match (ws, h.conn_info()) {
        // A signal can't say that nothing goes on later.
        (None, Some(engine)) if stop_work => {
            let again = greet(engine.port, &engine.token);
            let again = tokio::time::timeout(Duration::from_secs(1), again).await;
            again.ok().and_then(Result::ok).map(|(ws, _)| ws)
        }
        (ws, _) => ws,
    };
    let reap = match watch {
        ChildWatch::Spawned { child } => {
            shutdown::stop_and_reap(ws, frame, child, spawned_pid, SHUTDOWN_GRACE).await
        }
        ChildWatch::TakenOver => {
            shutdown::stop_and_see_gone(ws, frame, spawned_pid, SHUTDOWN_GRACE).await
        }
        // Another window's: never stopped from here (TD-5583, TD-5605).
        ChildWatch::Attached => return,
    };
    match reap {
        shutdown::Reap::Exited { code } => {
            log::info!("daemon exited cleanly after shutdown (code {code:?})");
        }
        shutdown::Reap::Killed => {
            log::warn!("daemon did not exit within grace; killed the process group");
        }
    }
}

/// End an engine whose start came to nothing. Asked with a signal first: a
/// killed one leaves the files that a packaged engine unpacked, about 90 MB,
/// and starts are now tried for as long as the app is open (TD-5583).
async fn reap_tree(child: &mut tokio::process::Child, spawned_pid: u32) {
    shutdown::shutdown_and_reap(None, child, spawned_pid, SHUTDOWN_GRACE).await;
}

/// In-app quit's `RunEvent::Exit` backstop. [`DaemonHandle::request_shutdown`]
/// has already run. Killing before that grace is what skipped the daemon's
/// shutdown when macOS delivered Exit while the leader was still closing.
/// A system quit does not call this; see [`system_exit`]. The daemon's
/// parent-pid watchdog covers a host that dies without either path.
pub fn best_effort_kill(handle: &DaemonHandle) {
    let Some(pid) = handle.child_pid() else {
        return;
    };
    let started = *handle.shutdown_started.lock().unwrap();
    let elapsed = started.map(|t| t.elapsed());
    match shutdown::exit_action(pid_is_alive(pid), elapsed, SHUTDOWN_GRACE) {
        shutdown::ExitAction::Noop => {}
        shutdown::ExitAction::Kill => daemon_pid::kill_spawned_group(pid),
        shutdown::ExitAction::Wait => {
            if let Some(started) = started {
                shutdown::block_until_leader_gone(pid, started + SHUTDOWN_GRACE);
            }
        }
    }
}

fn emit(h: &DaemonHandle, state: &str, port: Option<u16>, restart: u32) {
    let mut status = status_of(state, port, restart, h.status());
    // The window then has no button to start it again (TD-5605).
    status["shared"] = (state == "connected" && h.child_pid().is_none()).into();
    *h.said.lock().unwrap() = status.clone();
    (h.tell)(&status);
}

fn status_of(
    state: &str,
    port: Option<u16>,
    restart: u32,
    status: DaemonStatus,
) -> serde_json::Value {
    serde_json::json!({
        "state": state,
        "port": port,
        "restart": restart,
        "status": status.state_str(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_port_file_with_pid() {
        let pf: PortFile =
            serde_json::from_str(r#"{"port": 5111, "token": "deadbeef", "pid": 4242}"#).unwrap();
        assert_eq!(pf.port, 5111);
        assert_eq!(pf.token, "deadbeef");
        assert_eq!(pf.pid, 4242);
    }

    #[test]
    fn port_file_pid_defaults_to_zero_when_absent() {
        let pf: PortFile = serde_json::from_str(r#"{"port": 7, "token": "x"}"#).unwrap();
        assert_eq!(pf.pid, 0);
        assert_ne!(pf.pid, std::process::id()); // never matches a live child
    }

    #[test]
    fn tstd_path_env_wins_dev_resolution() {
        let argv = resolve_with(
            |name| (name == "TSTD_PATH").then(|| "/custom/tstd".into()),
            |_| None,
            || Some(PathBuf::from("/bundle/tstd")),
            true,
        )
        .unwrap();
        assert_eq!(argv, vec!["/custom/tstd".to_string()]);
    }

    #[test]
    fn dev_prefers_source_environment_over_sidecar() {
        // Once externalBin ships, `tauri dev` finds a packaged binary next
        // to the dev executable. Dev must keep tracking the checkout, not
        // latch onto it (TD-4809).
        let argv = resolve_with(
            |_| None,
            |_| None,
            || Some(PathBuf::from("/bundle/tstd")),
            true,
        )
        .unwrap();
        assert_ne!(argv, vec!["/bundle/tstd".to_string()]);
    }

    #[test]
    fn bundled_sidecar_wins_over_path_in_release() {
        // The version-locked binary inside the bundle beats whatever a
        // user happens to have installed on PATH (TD-1301) — and beats a
        // TSTD_PATH pointing elsewhere (TD-4809).
        let argv = resolve_with(
            |name| (name == "TSTD_PATH").then(|| "/custom/tstd".into()),
            |name| (name == "tstd").then(|| PathBuf::from("/usr/local/bin/tstd")),
            || Some(PathBuf::from("/bundle/tstd")),
            false,
        )
        .unwrap();
        assert_eq!(argv, vec!["/bundle/tstd".to_string()]);
    }

    #[test]
    fn release_build_refuses_tstd_path() {
        // A release binary runs its bundled daemon or PATH, never whatever
        // the environment names (TD-4809). Nothing resolvable but
        // TSTD_PATH → refuse rather than honor it.
        let result = resolve_with(
            |name| (name == "TSTD_PATH").then(|| "/custom/tstd".into()),
            |_| None,
            || None,
            false,
        );
        assert!(result.is_err());
    }

    #[test]
    fn release_build_falls_back_to_path_without_sidecar() {
        let argv = resolve_with(
            |_| None,
            |name| (name == "tstd").then(|| PathBuf::from("/usr/local/bin/tstd")),
            || None,
            false,
        )
        .unwrap();
        assert_eq!(argv, vec!["/usr/local/bin/tstd".to_string()]);
    }

    #[test]
    fn debug_fallback_resolves_something_when_neither_resolvable() {
        // In debug builds the fallback is the core venv's tstd (preferred)
        // or `uv run ... tstd`. Either way the last token names tstd.
        #[cfg(debug_assertions)]
        {
            let argv = resolve_with(|_| None, |_| None, || None, true).unwrap();
            assert!(!argv.is_empty());
            assert!(argv.last().unwrap().ends_with("tstd"));
        }
    }

    #[test]
    fn live_port_file_attaches_when_pid_is_this_process() {
        let dir = std::env::temp_dir().join(format!(
            "tstd-live-port-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let pid = std::process::id();
        std::fs::write(
            dir.join("port.json"),
            format!(r#"{{"port": 5111, "token": "deadbeef", "pid": {pid}}}"#),
        )
        .unwrap();
        let pf = live_port_file(&dir).expect("live pid must attach, not spawn");
        assert_eq!(pf.pid, pid);
        assert!(!should_spawn_new_daemon(pf.pid, pid_is_alive(pf.pid)));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn live_port_file_ignores_dead_or_zero_pid() {
        let dir = std::env::temp_dir().join(format!(
            "tstd-dead-port-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(
            dir.join("port.json"),
            r#"{"port": 7, "token": "x", "pid": 0}"#,
        )
        .unwrap();
        assert!(live_port_file(&dir).is_none());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn data_dir_leaf_matches_python() {
        let base = std::env::temp_dir().join(format!(
            "tstd-data-leaf-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&base).unwrap();
        let resolved = resolve_data_dir(&base);
        assert_eq!(resolved, base.join(DATA_DIR_NAME));
        assert!(!resolved.exists());
        let _ = std::fs::remove_dir_all(&base);
    }

    #[cfg(any(
        target_os = "linux",
        target_os = "freebsd",
        target_os = "netbsd",
        target_os = "openbsd"
    ))]
    #[test]
    fn linux_data_dir_renames_reverse_dns_leftover() {
        let base = std::env::temp_dir().join(format!(
            "tstd-data-mig-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let legacy = base.join("com.thatsimpletech.tstdesk");
        std::fs::create_dir_all(&legacy).unwrap();
        std::fs::write(legacy.join("port.json"), "{}").unwrap();
        let resolved = resolve_data_dir(&base);
        assert_eq!(resolved, base.join("tst-desk"));
        assert!(resolved.join("port.json").is_file());
        assert!(!legacy.exists());
        let _ = std::fs::remove_dir_all(&base);
    }

    #[cfg(any(
        target_os = "linux",
        target_os = "freebsd",
        target_os = "netbsd",
        target_os = "openbsd"
    ))]
    #[test]
    fn linux_data_dir_does_not_merge_two_live_trees() {
        let base = std::env::temp_dir().join(format!(
            "tstd-data-both-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let canonical = base.join("tst-desk");
        let legacy = base.join("com.thatsimpletech.tstdesk");
        std::fs::create_dir_all(&canonical).unwrap();
        std::fs::create_dir_all(&legacy).unwrap();
        std::fs::write(canonical.join("config.yaml"), "canonical: true\n").unwrap();
        std::fs::write(legacy.join("port.json"), "{}").unwrap();
        let resolved = resolve_data_dir(&base);
        assert_eq!(resolved, canonical);
        assert!(canonical.join("config.yaml").is_file());
        assert!(legacy.join("port.json").is_file());
        let _ = std::fs::remove_dir_all(&base);
    }
}

#[cfg(test)]
mod heartbeat_tests {
    use super::heartbeat_fresh;
    use super::{heartbeat_progress, ProgressWatch, PROGRESS_STALL};
    use std::time::{Duration, SystemTime, UNIX_EPOCH};

    fn dir() -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!(
            "tst-heartbeat-{}-{}",
            std::process::id(),
            SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()
        ));
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    fn beat(dir: &std::path::Path, pid: u32, age: f64) {
        let at = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs_f64() - age;
        let body = format!(r#"{{"pid": {pid}, "phase": "starting", "at": {at}}}"#);
        std::fs::write(dir.join("starting.json"), body).unwrap();
    }

    #[tokio::test]
    async fn a_fresh_beat_from_our_daemon_keeps_the_host_waiting() {
        let d = dir();
        let me = std::process::id();
        beat(&d, me, 1.0);
        assert!(heartbeat_fresh(&d, me, Duration::from_secs(15)).await);
    }

    #[tokio::test]
    async fn a_stale_or_missing_beat_does_not() {
        let d = dir();
        let me = std::process::id();
        assert!(!heartbeat_fresh(&d, me, Duration::from_secs(15)).await);
        beat(&d, me, 60.0);
        assert!(!heartbeat_fresh(&d, me, Duration::from_secs(15)).await);
    }

    #[tokio::test]
    async fn another_processs_beat_does_not() {
        let d = dir();
        beat(&d, 1, 0.0);
        assert!(!heartbeat_fresh(&d, std::process::id(), Duration::from_secs(15)).await);
    }

    #[test]
    fn a_count_that_moves_is_progress_and_one_that_holds_is_a_hang() {
        let start = tokio::time::Instant::now();
        let mut watch = ProgressWatch::default();
        assert!(watch.moving(Some(1), start));
        assert!(watch.moving(Some(2), start + Duration::from_secs(20)));
        assert!(watch.moving(Some(2), start + Duration::from_secs(45)));
        assert!(!watch.moving(Some(2), start + Duration::from_secs(51)));
        assert!(watch.moving(Some(3), start + Duration::from_secs(52)));
        assert!(PROGRESS_STALL == Duration::from_secs(30));
    }

    #[test]
    fn an_older_daemon_without_a_count_is_judged_by_its_beat_alone() {
        let mut watch = ProgressWatch::default();
        assert!(watch.moving(None, tokio::time::Instant::now() + Duration::from_secs(600)));
    }

    #[tokio::test]
    async fn the_count_is_read_only_from_our_own_daemon() {
        let d = dir();
        let me = std::process::id();
        std::fs::write(
            d.join("starting.json"),
            format!(r#"{{"pid": {me}, "phase": "reviving 3/9", "progress": 41, "at": 0}}"#),
        )
        .unwrap();
        assert_eq!(heartbeat_progress(&d, me).await, Some(41));
        std::fs::write(d.join("starting.json"), r#"{"pid": 1, "progress": 41, "at": 0}"#).unwrap();
        assert_eq!(heartbeat_progress(&d, me).await, None);
    }

    /// The audit of 0.5.8: a daemon that hangs before listening, its beat
    /// thread still writing, was waited on for the whole 300 s ceiling.
    #[tokio::test(start_paused = true)]
    async fn a_daemon_whose_count_never_moves_is_given_up_on_at_30s_not_300s() {
        let d = dir();
        let me = std::process::id();
        let path = d.join("starting.json");
        let writer = {
            let path = path.clone();
            tokio::spawn(async move {
                loop {
                    let at = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs_f64();
                    let body =
                        format!(r#"{{"pid": {me}, "phase": "starting", "progress": 7, "at": {at}}}"#);
                    let _ = std::fs::write(&path, body);
                    tokio::time::sleep(Duration::from_secs(1)).await;
                }
            })
        };
        let started = tokio::time::Instant::now();
        let result = super::wait_for_port_file(&d, me, Duration::from_secs(1)).await;
        let waited = started.elapsed();
        writer.abort();
        assert!(result.is_err());
        assert!(waited < Duration::from_secs(40), "waited {waited:?}");
    }
}

#[cfg(all(test, unix))]
#[path = "supervision_tests.rs"]
mod supervision_tests;

#[cfg(all(test, unix))]
#[path = "outlive_tests.rs"]
mod outlive_tests;
