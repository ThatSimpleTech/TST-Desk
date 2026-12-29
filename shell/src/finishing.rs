//! "Keep working" (TD-5603): the windows go, the agents finish, the app quits.
//!
//! The tray icon stays and says what is going on. Without a tray the windows
//! are minimised, so that there is a way back. Showing a window ends it: the
//! app then stays open as before. An update that restarts the app meanwhile
//! hands it on ([`crate::background`]).

use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::time::Duration;

use tauri::AppHandle;

use crate::host::Host;

/// So often in a row nothing may be at work. The engine counts an unattended
/// run between two of its turns too; this is for what begins just as something
/// else ends, a job that falls due or a message from a phone.
const IDLE_LOOKS: u32 = 3;
/// Hiding one window gives another the focus, which is no sign of a person.
const SETTLE: Duration = Duration::from_millis(500);

/// Where "Keep working" stands.
pub(crate) struct Finishing {
    /// Counts each beginning and each window shown: a run that finds another
    /// number than its own has ended.
    run: AtomicU32,
    wanted: AtomicBool,
    /// Once the windows have settled.
    on: AtomicBool,
    /// How often the engine is asked what is running.
    look_every: Duration,
}

pub(crate) static OF_THE_APP: Finishing = Finishing::new(Duration::from_secs(3));

impl Finishing {
    pub(crate) const fn new(look_every: Duration) -> Self {
        Self {
            run: AtomicU32::new(0),
            wanted: AtomicBool::new(false),
            on: AtomicBool::new(false),
            look_every,
        }
    }

    /// Whether the app quits by itself once the work is done.
    pub(crate) fn is_on(&self) -> bool {
        self.on.load(Ordering::SeqCst)
    }

    /// The same, and already while the windows go.
    pub(crate) fn is_wanted(&self) -> bool {
        self.wanted.load(Ordering::SeqCst)
    }

    fn begin(&self) -> u32 {
        self.wanted.store(true, Ordering::SeqCst);
        self.run.fetch_add(1, Ordering::SeqCst) + 1
    }

    fn goes_on(&self, run: u32) -> bool {
        self.run.load(Ordering::SeqCst) == run
    }

    /// Whether the app would have quit by itself.
    fn end(&self) -> bool {
        self.run.fetch_add(1, Ordering::SeqCst);
        self.wanted.store(false, Ordering::SeqCst);
        self.on.swap(false, Ordering::SeqCst)
    }
}

/// The end is reached when nothing was at work for a few looks in a row. An
/// engine that says nothing (`None`) may be starting again, with its work.
#[derive(Default)]
struct Idle(u32);

impl Idle {
    fn is_done(&mut self, working: Option<usize>) -> bool {
        self.0 = if working == Some(0) { self.0 + 1 } else { 0 };
        self.0 >= IDLE_LOOKS
    }
}

pub(crate) fn begin<H: Host>(host: &H) {
    tauri::async_runtime::spawn(finish(host.clone()));
}

async fn finish<H: Host>(host: H) {
    let with_tray = host.has_tray().await;
    if !with_tray && host.windows() == 0 {
        // The last window was closed for this quit: one to come back to.
        host.show_a_window();
    }
    host.put_windows_away(with_tray);
    host.show_dock_icon(false);

    let finishing = host.finishing();
    let run = finishing.begin();
    tokio::time::sleep(SETTLE).await;
    if !finishing.goes_on(run) {
        return;
    }
    finishing.on.store(true, Ordering::SeqCst);
    log::info!("the windows are closed; TST Desk quits when the agents are done");
    let mut idle = Idle::default();
    loop {
        let daemon = host.daemon();
        let working = daemon.work_to_finish().await;
        if !finishing.goes_on(run) {
            return;
        }
        if daemon.does_not_come_back() {
            // The work can't be finished, and only a window can say so. It has
            // the button that starts the engine again.
            log::warn!("the engine can't be started; showing a window");
            host.show_a_window();
            return;
        }
        if working.is_some_and(|n| n > 0) {
            host.set_quit_label(working);
        }
        if idle.is_done(working) {
            log::info!("the agents are done; quitting");
            host.request_quit();
            return;
        }
        tokio::time::sleep(finishing.look_every).await;
        if !finishing.goes_on(run) {
            return;
        }
    }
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
pub(crate) fn window_shown<H: Host>(host: &H) {
    host.show_dock_icon(true);
    if host.finishing().end() {
        log::info!("a window was opened; TST Desk stays open when the agents are done");
        host.set_quit_label(None);
    }
}

/// A window came to the front by a way that says nothing else: the task bar,
/// a notice.
pub(crate) fn window_focused<H: Host>(host: &H) {
    if host.finishing().is_on() {
        window_shown(host);
    } else {
        host.show_dock_icon(true);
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
        // A job begins, and the engine is started again.
        assert_eq!(looks(&[Some(0), Some(1), Some(0), Some(0)]), None);
        assert_eq!(looks(&[Some(0), Some(0), None, Some(0), Some(0)]), None);
    }
}
