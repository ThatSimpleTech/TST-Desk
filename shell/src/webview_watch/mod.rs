//! A web view that cannot draw is never left blank (TD-5427).
//!
//! On Linux a WebKitGTK web process that aborts at start (an EGL display it
//! cannot create, for one) left a window with a menu bar, nothing in it and
//! nothing said. The host now waits for the window's ready signal
//! ([`ui_painted`]). If the web process dies first, or the signal does not
//! come, the app replaces itself once with compositing disabled; if that
//! fails too, a native dialog says why and the app exits with an error.
//!
//! The whole app is replaced rather than the web view because WebKitGTK reads
//! [`decide::COMPOSITING_VAR`] once per process. macOS and Windows log the
//! ready signal and do nothing else: the remedy is WebKitGTK's.

mod decide;
#[cfg(target_os = "linux")]
mod stderr_relay;

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use tauri::plugin::{Builder, TauriPlugin};
use tauri::{AppHandle, Manager, WebviewWindow, Wry};
use tauri_plugin_dialog::{DialogExt, MessageDialogKind};

use crate::daemon::coworker::MAIN_WINDOW_LABEL;
use decide::{dialog_text, Action, Start, Tick, Watch, Window};
use decide::{COMPOSITING_VAR, EGL_VENDOR_VAR};

/// Set on the relaunched process, holding why. Read and removed at start.
const RELAUNCH_VAR: &str = "TST_DESK_COMPOSITING_RELAUNCH";
/// How tstd learns of the relaunch, for Doctor (`core/tstd/display_notice.py`).
const DAEMON_NOTICE_VAR: &str = "TST_DESK_DISPLAY_NOTICE";
/// Overrides [`PAINT_WAIT`], in whole seconds, so a test need not sit it out.
const WAIT_VAR: &str = "TST_DESK_PAINT_TIMEOUT_SECS";
/// A working window signals within a couple of seconds, and a web process
/// that dies is acted on at once. This long wait is only for a view that
/// stays alive and silent; it is generous because acting on a slow but
/// healthy start would restart the app, and a second slow start would end it.
const PAINT_WAIT: Duration = Duration::from_secs(20);
/// Time for the relay to hand over the lines a dead web process printed.
const RELAY_DRAIN: Duration = Duration::from_millis(200);

static START: OnceLock<Start> = OnceLock::new();
static LAUNCHED: OnceLock<Instant> = OnceLock::new();
/// A relaunch or the error dialog is under way: no window is to be shown.
static ACTING: AtomicBool = AtomicBool::new(false);
static GAVE_UP: AtomicBool = AtomicBool::new(false);

struct Shared(Mutex<Watch>);

/// Read how this process was started and set up the stderr relay. First in
/// `run()`: it forks, and it edits the environment, before any thread exists.
pub(crate) fn before_start() {
    LAUNCHED.get_or_init(Instant::now);
    #[cfg(target_os = "linux")]
    stderr_relay::install();
    let start = Start {
        relaunched: std::env::var(RELAUNCH_VAR).ok(),
        compositing_var: std::env::var_os(COMPOSITING_VAR)
            .map(|v| v.to_string_lossy().into_owned()),
    };
    // Not for tstd, an update's relaunch or anything else this app starts.
    std::env::remove_var(RELAUNCH_VAR);
    START.get_or_init(|| start);
}

fn relaunch_reason() -> Option<&'static str> {
    START.get()?.relaunched.as_deref()
}

/// Whether this host set [`COMPOSITING_VAR`] itself. A process it starts to
/// replace the app (the updater) must not inherit it as the person's choice.
pub(crate) fn drop_own_variable(command: &mut std::process::Command) {
    if relaunch_reason().is_some() {
        command.env_remove(COMPOSITING_VAR);
    }
}

/// Tell the daemon being spawned why the window was relaunched, if it was.
pub(crate) fn tell_daemon(command: &mut tokio::process::Command) {
    match relaunch_reason() {
        Some(reason) => command.env(DAEMON_NOTICE_VAR, reason),
        None => command.env_remove(DAEMON_NOTICE_VAR),
    };
}

/// A relaunch or the error dialog is under way, so a blank window must not
/// be raised by the tray or a second launch.
pub(crate) fn window_withheld() -> bool {
    ACTING.load(Ordering::SeqCst)
}

/// The exit code a quit should end with.
/// Set when Quit is asked for while a relaunch waits for tstd to stop.
static RELAUNCH_CANCELLED: AtomicBool = AtomicBool::new(false);

/// Quit wins over a relaunch still waiting (TD-5427 review round 1): before,
/// tray Quit did nothing, as a quit was already under way for the relaunch.
pub(crate) fn cancel_relaunch() {
    RELAUNCH_CANCELLED.store(true, Ordering::SeqCst);
}

/// Text GTK's message dialog shows as written: it reads the message as a
/// printf format, so a `%` from an environment variable or a path crashed
/// it, and a NUL cut it short (TD-5427 review round 1).
fn dialog_safe(text: &str) -> String {
    let clean = text.replace('\0', "");
    if cfg!(target_os = "linux") {
        clean.replace('%', "%%")
    } else {
        clean
    }
}

pub(crate) fn exit_code() -> i32 {
    i32::from(GAVE_UP.load(Ordering::SeqCst))
}

pub(crate) fn plugin() -> TauriPlugin<Wry> {
    Builder::new("webview-watch")
        .setup(|app, _| {
            let start = START.get().cloned().unwrap_or_default();
            app.manage(Shared(Mutex::new(Watch::new(start))));
            Ok(())
        })
        .on_webview_ready(|webview| {
            #[cfg(target_os = "linux")]
            if webview.label() == MAIN_WINDOW_LABEL {
                watch_web_process(&webview);
            }
            #[cfg(not(target_os = "linux"))]
            let _ = webview;
        })
        .build()
}

/// Tauri reports a dead web process on Apple platforms only, so this takes
/// WebKitGTK's own signal.
#[cfg(target_os = "linux")]
fn watch_web_process(webview: &tauri::Webview<Wry>) {
    use webkit2gtk::{WebProcessTerminationReason as Reason, WebViewExt};

    let app = webview.app_handle().clone();
    let connected = webview.with_webview(move |platform| {
        platform
            .inner()
            .connect_web_process_terminated(move |_, reason| {
                let how = match reason {
                    Reason::Crashed => "crashed",
                    Reason::ExceededMemoryLimit => "exceeded its memory limit",
                    _ => "was terminated",
                };
                web_process_died(&app, how);
            });
    });
    if let Err(e) = connected {
        log::warn!("the web process is not watched: {e}");
    }
}

#[cfg(target_os = "linux")]
fn web_process_died(app: &AppHandle, how: &'static str) {
    if crate::is_quitting() {
        return;
    }
    let state = window_state(app);
    let action = watch(app).web_process_ended(state, how);
    log::warn!("the web process {how}");
    if let Some(action) = action {
        act(app, action);
    }
}

/// Call before the main window is shown: its page may be gone.
pub(crate) fn before_it_is_shown(app: &AppHandle) {
    let action = watch(app).about_to_be_shown();
    if let Some(action) = action {
        act(app, action);
    }
}

fn watch(app: &AppHandle) -> std::sync::MutexGuard<'_, Watch> {
    app.state::<Shared>()
        .inner()
        .0
        .lock()
        .unwrap_or_else(|e| e.into_inner())
}

/// The window drew its first frame (`ui/src/lib/paint-signal.ts`).
#[tauri::command]
pub(crate) fn ui_painted(window: WebviewWindow) {
    if window.label() != MAIN_WINDOW_LABEL {
        return;
    }
    if watch(window.app_handle()).painted() {
        let after = LAUNCHED.get().map(|t| t.elapsed()).unwrap_or_default();
        // package.yml's launch gate looks for the first three words.
        log::info!(
            "main window painted (UI ready signal) {:.1} s after launch{}",
            after.as_secs_f32(),
            if relaunch_reason().is_some() {
                ", relaunched without compositing"
            } else {
                ""
            }
        );
    }
}

fn paint_wait(value: Option<&str>) -> Duration {
    value
        .and_then(|v| v.trim().parse().ok())
        .filter(|secs| *secs > 0)
        .map_or(PAINT_WAIT, Duration::from_secs)
}

/// Start waiting for the ready signal. Call once the daemon is managed.
/// *background*: the app was started without a window.
pub(crate) fn start(app: &AppHandle, background: bool) {
    if background {
        watch(app).begins_out_of_sight();
    }
    if let Some(reason) = relaunch_reason() {
        log::warn!(
            "relaunched with {COMPOSITING_VAR}=1 because the web view did not draw ({reason})"
        );
    }
    if !cfg!(target_os = "linux") {
        return;
    }
    let wait = paint_wait(std::env::var(WAIT_VAR).ok().as_deref());
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        loop {
            tokio::time::sleep(wait).await;
            if crate::is_quitting() {
                return;
            }
            let state = window_state(&app);
            let tick = watch(&app).deadline(state, wait);
            match tick {
                Tick::WaitAgain => continue,
                Tick::Stop => return,
                Tick::Act(action) => {
                    let handle = app.clone();
                    if let Err(e) = app.run_on_main_thread(move || act(&handle, action)) {
                        log::error!("could not act on the blank window: {e}");
                    }
                    return;
                }
            }
        }
    });
}

fn window_state(app: &AppHandle) -> Window {
    match app.get_webview_window(MAIN_WINDOW_LABEL) {
        None => Window::Closed,
        Some(w) => {
            let hidden = !w.is_visible().unwrap_or(true) || w.is_minimized().unwrap_or(false);
            if hidden {
                Window::Hidden
            } else {
                Window::Shown
            }
        }
    }
}

/// Runs on the main thread.
fn act(app: &AppHandle, action: Action) {
    if action == Action::Reload {
        log::info!("loading the page of the window anew");
        let window = app.get_webview_window(MAIN_WINDOW_LABEL);
        if let Some(Err(e)) = window.map(|w| w.reload()) {
            log::warn!("the page could not be loaded anew: {e}");
        }
        return;
    }
    ACTING.store(true, Ordering::SeqCst);
    for window in app.webview_windows().values() {
        let _ = window.hide();
    }
    match action {
        Action::Relaunch { reason } => relaunch(app, reason),
        Action::GiveUp { reason } => give_up(app, reason),
        Action::Reload => {}
    }
}

fn web_line() -> Option<String> {
    #[cfg(target_os = "linux")]
    return stderr_relay::last_line();
    #[cfg(not(target_os = "linux"))]
    None
}

fn said(line: Option<&str>) -> String {
    line.map(|l| format!("; the web process said: {l}"))
        .unwrap_or_default()
}

/// Stop tstd the way Quit does, then replace this process.
fn relaunch(app: &AppHandle, reason: String) {
    if !crate::begin_quit() {
        return;
    }
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(RELAY_DRAIN).await;
        log::warn!(
            "the web view did not draw ({reason}){}; relaunching once with {COMPOSITING_VAR}=1",
            said(web_line().as_deref())
        );
        // No time limit: a tstd still starting is stopped once it answers,
        // so the next one finds the data folder free. The supervisor bounds
        // that start itself.
        let daemon = app.state::<crate::DaemonHandle>().inner().clone();
        let embeddings = app.state::<crate::EmbeddingsHandle>().inner().clone();
        daemon.request_shutdown();
        embeddings.request_shutdown();
        tokio::join!(daemon.wait_for_done(), embeddings.wait_for_done());
        if RELAUNCH_CANCELLED.load(Ordering::SeqCst) {
            log::info!("quit was asked for while the relaunch waited; quitting instead");
            crate::end_process(app, exit_code());
            return;
        }
        let handle = app.clone();
        if let Err(e) = app.run_on_main_thread(move || replace_process(&handle, reason)) {
            log::error!("could not relaunch: {e}");
        }
    });
}

/// Same program, arguments and process id, with compositing disabled.
fn replace_process(app: &AppHandle, reason: String) {
    app.cleanup_before_exit();
    // The new process must be able to claim the single-instance name.
    tauri_plugin_single_instance::destroy(app);
    #[cfg(unix)]
    let error = {
        use std::os::unix::process::CommandExt;
        match std::env::current_exe() {
            Ok(exe) => {
                #[cfg(target_os = "linux")]
                stderr_relay::restore();
                std::process::Command::new(exe)
                    // Only a window that somebody opened is judged, so
                    // the next one is shown as well.
                    .args(crate::background::without(std::env::args_os().skip(1)))
                    .env(COMPOSITING_VAR, "1")
                    .env(RELAUNCH_VAR, &reason)
                    .exec()
                    .to_string()
            }
            Err(e) => e.to_string(),
        }
    };
    #[cfg(not(unix))]
    let error = "relaunching is not supported here".to_string();
    // exec returns only when it failed.
    log::error!("could not relaunch: {error}");
    give_up(app, format!("{reason}; the relaunch failed: {error}"));
}

/// Say what happened in a native dialog, then quit with an error.
fn give_up(app: &AppHandle, reason: String) {
    GAVE_UP.store(true, Ordering::SeqCst);
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(RELAY_DRAIN).await;
        let start = watch(&app).start().clone();
        let line = web_line();
        let log_line = format!("the web view did not draw ({reason}); giving up");
        log::error!("{log_line}{}", said(line.as_deref()));
        let log_file = crate::daemon::log_files::logs_dir(&crate::daemon::data_dir())
            .join("host.log")
            .display()
            .to_string();
        let egl = std::env::var(EGL_VENDOR_VAR).ok();
        let text = dialog_text(
            &start,
            &log_line,
            line.as_deref(),
            egl.as_deref(),
            &log_file,
        );
        // Also on stderr, for a launch from a terminal or a script.
        eprintln!("TST Desk: {}", text.replace('\0', ""));
        let handle = app.clone();
        // OK ends the process: request_quit did nothing once the relaunch had
        // begun the quit, leaving a hidden process (TD-5427 review round 1).
        app.dialog()
            .message(dialog_safe(&text))
            .title("TST Desk cannot draw its window")
            .kind(MessageDialogKind::Error)
            .show(move |_| crate::end_process(handle, exit_code()));
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dialog_text_with_percent_and_nul_is_shown_as_written() {
        let raw = "__EGL_VENDOR_LIBRARY_FILENAMES=/x/%s%n.json\0tail";
        let safe = dialog_safe(raw);
        assert!(!safe.contains('\0'));
        if cfg!(target_os = "linux") {
            assert!(safe.contains("%%s%%n"));
        }
    }

    #[test]
    fn quit_during_a_relaunch_cancels_it() {
        RELAUNCH_CANCELLED.store(false, Ordering::SeqCst);
        cancel_relaunch();
        assert!(RELAUNCH_CANCELLED.load(Ordering::SeqCst));
        RELAUNCH_CANCELLED.store(false, Ordering::SeqCst);
    }


    #[test]
    fn the_wait_defaults_and_can_be_overridden() {
        assert_eq!(paint_wait(None), PAINT_WAIT);
        assert_eq!(paint_wait(Some("3")), Duration::from_secs(3));
        assert_eq!(paint_wait(Some("0")), PAINT_WAIT);
        assert_eq!(paint_wait(Some("soon")), PAINT_WAIT);
    }
}
