//! "Keep working" (TD-5603): the windows go, the agents finish, the app quits.
//!
//! The tray icon stays and says what is going on. Without a tray the windows
//! are minimised, so that there is a way back. Showing a window ends it: the
//! app then stays open as before.

use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::time::Duration;

use tauri::{AppHandle, Manager};

use crate::daemon::coworker::viewer_window_count;
use crate::daemon::DaemonHandle;
use crate::{quick_entry, tray};

/// How often the engine is asked what is running.
const LOOK_EVERY: Duration = Duration::from_secs(3);
/// So often in a row nothing may run: an unattended run or a queued message
/// begins its next turn a moment after the last one.
const IDLE_LOOKS: u32 = 3;
/// Hiding one window gives another the focus, which is no sign of a person.
const SETTLE: Duration = Duration::from_millis(500);

static ON: AtomicBool = AtomicBool::new(false);
/// Counts each beginning and each window shown: a run that finds another
/// number than its own has ended.
static RUN: AtomicU32 = AtomicU32::new(0);

/// Whether the app quits by itself once the work is done.
pub(crate) fn is_on() -> bool {
    ON.load(Ordering::SeqCst)
}

/// The end is reached when nothing ran for a few looks in a row. An engine
/// that says nothing (`None`) may be starting again, with its work.
#[derive(Default)]
struct Idle(u32);

impl Idle {
    fn is_done(&mut self, working: Option<usize>) -> bool {
        self.0 = if working == Some(0) { self.0 + 1 } else { 0 };
        self.0 >= IDLE_LOOKS
    }
}

pub(crate) fn begin(app: &AppHandle) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        hide_windows(&app).await;
        let run = RUN.fetch_add(1, Ordering::SeqCst) + 1;
        tokio::time::sleep(SETTLE).await;
        if RUN.load(Ordering::SeqCst) != run {
            return;
        }
        ON.store(true, Ordering::SeqCst);
        log::info!("the windows are closed; TST Desk quits when the agents are done");
        let mut idle = Idle::default();
        while RUN.load(Ordering::SeqCst) == run {
            let daemon = app.state::<DaemonHandle>().inner().clone();
            let working = daemon.work_at_stake().await;
            if RUN.load(Ordering::SeqCst) != run {
                return;
            }
            if working.is_some_and(|n| n > 0) {
                tray::set_quit_label(&app, working);
            }
            if idle.is_done(working) {
                log::info!("the agents are done; quitting");
                crate::request_quit(&app);
                return;
            }
            tokio::time::sleep(LOOK_EVERY).await;
        }
    });
}

async fn hide_windows(app: &AppHandle) {
    let with_tray = {
        let app = app.clone();
        let shown = tokio::task::spawn_blocking(move || tray::is_shown(&app)).await;
        shown.unwrap_or(false)
    };
    let labels = app.webview_windows();
    if !with_tray && viewer_window_count(labels.keys().map(String::as_str)) == 0 {
        // The last window was closed for this quit: one to come back to.
        crate::show_any_window(app);
    }
    for (label, window) in app.webview_windows() {
        if label == quick_entry::WINDOW_LABEL {
            continue;
        }
        let gone = if with_tray {
            window.hide()
        } else {
            window.minimize()
        };
        if let Err(e) = gone {
            log::warn!("could not put the window {label} away: {e}");
        }
    }
    show_dock_icon(app, false);
    crate::emit_window_visibility(app, false);
}

/// macOS: an app without a window has no icon in the Dock either.
pub(crate) fn show_dock_icon(app: &AppHandle, shown: bool) {
    #[cfg(target_os = "macos")]
    {
        static HIDDEN: AtomicBool = AtomicBool::new(false);
        if HIDDEN.swap(!shown, Ordering::SeqCst) != !shown {
            let policy = if shown {
                tauri::ActivationPolicy::Regular
            } else {
                tauri::ActivationPolicy::Accessory
            };
            let _ = app.set_activation_policy(policy);
        }
    }
    #[cfg(not(target_os = "macos"))]
    let _ = (app, shown);
}

/// A window is in front of the person again.
pub(crate) fn window_shown(app: &AppHandle) {
    show_dock_icon(app, true);
    RUN.fetch_add(1, Ordering::SeqCst);
    if ON.swap(false, Ordering::SeqCst) {
        log::info!("a window was opened; TST Desk stays open when the agents are done");
        tray::set_quit_label(app, None);
    }
}

/// A window came to the front by a way that says nothing else: the task bar,
/// a notice.
pub(crate) fn window_focused(app: &AppHandle) {
    if is_on() {
        window_shown(app);
    } else {
        show_dock_icon(app, true);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn done_means_nothing_ran_for_a_while() {
        let looks = |looks: &[Option<usize>]| {
            let mut idle = Idle::default();
            looks.iter().position(|working| idle.is_done(*working))
        };
        assert_eq!(looks(&[Some(0), Some(0), Some(0)]), Some(2));
        // Between two turns of one run, and while the engine starts again.
        assert_eq!(looks(&[Some(0), Some(1), Some(0), Some(0)]), None);
        assert_eq!(looks(&[Some(0), Some(0), None, Some(0), Some(0)]), None);
    }
}
