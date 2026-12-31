//! Starting the engine again (TD-5583).
//!
//! The host gave up after three failed starts, and only quitting the app
//! helped. It now goes on trying: three quick tries, then with a pause that
//! grows. The window says so and has a button that starts the engine at once.

use std::sync::atomic::Ordering;
use std::time::Duration;

use tauri::AppHandle;

use super::{emit, DaemonHandle, DaemonStatus, MAX_RESTARTS};

/// An engine that ran for less than this counts as one more failed start.
/// The count was cleared at every connect, so an engine that died a second
/// after it was started again without end and without a word.
pub(super) const LIVED: Duration = Duration::from_secs(60);
/// The pause after the quick tries. It doubles from try to try...
const PAUSE: Duration = Duration::from_secs(30);
/// ...up to this. A packaged engine that has to be killed while it starts
/// leaves about 90 MB in the temp folder of Windows, so not every minute.
const LONGEST_PAUSE: Duration = Duration::from_secs(30 * 60);

/// 0.5 s, 1 s, 1.5 s; then 30 s, 1 min, 2 min ... 30 min.
pub(super) fn crash_backoff(restart: u32) -> Duration {
    if restart <= MAX_RESTARTS {
        return Duration::from_millis(500 * u64::from(restart));
    }
    let doubled = 2u32.saturating_pow(restart - MAX_RESTARTS - 1);
    PAUSE.saturating_mul(doubled).min(LONGEST_PAUSE)
}

/// The pause before the next try. Ends early when the person asks for a
/// start, which also begins the count anew, or quits.
pub(super) async fn pause(h: &DaemonHandle, restart: &mut u32) {
    *restart = restart.saturating_add(1);
    h.set_conn(None);
    let pause = crash_backoff(*restart);
    log::warn!("tstd is not running; try {restart} in {pause:?}");
    h.set_status(DaemonStatus::Crashed { restart: *restart });
    // Listening before the window hears of it, so no press is lost.
    let asked = h.again.notified();
    emit(h, "crashed", None, *restart);
    tokio::select! {
        () = tokio::time::sleep(pause) => {}
        () = h.asked_to_stop() => {}
        () = asked => *restart = 0,
    }
}

impl DaemonHandle {
    /// The button "Start the engine again": ends the pause between two
    /// tries, or stops the running engine and starts a new one. Does
    /// nothing while a start is under way, or to another window's engine.
    pub fn start_again(&self) {
        log::info!("the person asked for a new start of tstd");
        self.again.notify_waiters();
    }

    /// Resolves once a quit was asked for.
    pub(super) async fn asked_to_stop(&self) {
        loop {
            // Taken before the look, so that a quit in between is not lost.
            let notified = self.shutdown_notify.notified();
            if self.shutdown.load(Ordering::SeqCst) {
                return;
            }
            notified.await;
        }
    }

    /// The same, for a quit that does not wait for an engine to start.
    pub(super) async fn asked_to_drop_a_start(&self) {
        self.asked_to_stop().await;
        if self.quit_finishes_a_start() {
            std::future::pending::<()>().await;
        }
    }

    /// Whether the quick tries to start the engine came to nothing. The host
    /// goes on trying, with a pause that grows.
    pub(crate) fn does_not_come_back(&self) -> bool {
        matches!(self.status(), DaemonStatus::Crashed { restart } if restart > MAX_RESTARTS)
    }
}

#[tauri::command]
pub fn start_engine_again(state: tauri::State<DaemonHandle>) {
    state.start_again();
}

/// What the host last said about the engine. A window that opens later, or
/// that was not listening yet, asks (EN-83).
#[tauri::command]
pub fn daemon_status(state: tauri::State<DaemonHandle>) -> serde_json::Value {
    state.said.lock().unwrap().clone()
}

/// Tells every window.
pub(super) fn tell_windows(app: AppHandle) -> super::Tell {
    use tauri::Emitter;
    std::sync::Arc::new(move |status: &serde_json::Value| {
        let _ = app.emit("daemon-status", status);
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn three_quick_tries_then_a_pause_that_grows() {
        let secs: Vec<f64> = (1..=11).map(|n| crash_backoff(n).as_secs_f64()).collect();
        assert_eq!(
            secs,
            [0.5, 1.0, 1.5, 30.0, 60.0, 120.0, 240.0, 480.0, 960.0, 1800.0, 1800.0]
        );
        assert_eq!(crash_backoff(u32::MAX), LONGEST_PAUSE);
    }
}
