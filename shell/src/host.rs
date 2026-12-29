//! What quitting, "Keep working" and an update need of the app (TD-5603).
//!
//! The decisions of [`quit_question`], [`finishing`] and [`updater`] go through
//! [`Host`], so that their tests can put a stand-in without windows in the
//! app's place, with a real supervisor and a stand-in engine behind it.
//!
//! [`updater`]: crate::updater

use std::future::Future;
use std::sync::atomic::AtomicBool;

use tauri::{AppHandle, Manager};
use tauri_plugin_dialog::{
    DialogExt, MessageDialogButtons, MessageDialogKind, MessageDialogResult,
};

use crate::daemon::coworker::viewer_window_count;
use crate::daemon::DaemonHandle;
use crate::finishing::{self, Finishing};
use crate::{background, quick_entry, quit_question, tray, webview_watch};

pub(crate) trait Host: Clone + Send + Sync + 'static {
    fn daemon(&self) -> DaemonHandle;
    fn finishing(&self) -> &Finishing;
    /// Whether a question about leaving is open: a second Quit adds none.
    fn asking(&self) -> &AtomicBool;

    fn is_quitting(&self) -> bool;
    /// Quits without a question.
    fn request_quit(&self);

    /// The label of the button that was pressed; `None` when the dialog was
    /// closed. The first button of *buttons* is the main one.
    fn ask(
        &self,
        title: &str,
        text: &str,
        buttons: &[&str],
    ) -> impl Future<Output = Option<String>> + Send;

    /// Whether there is an icon that a person can see and click.
    fn has_tray(&self) -> impl Future<Output = bool> + Send;
    fn set_quit_label(&self, finishing: Option<usize>);

    fn windows(&self) -> usize;
    /// Whether the person has a window in front of them, or in the task bar.
    fn a_window_is_open(&self) -> bool;
    fn show_a_window(&self);
    /// Hides them, or without a tray minimises them.
    fn put_windows_away(&self, with_tray: bool);
    fn show_dock_icon(&self, shown: bool);
}

impl Host for AppHandle {
    fn daemon(&self) -> DaemonHandle {
        self.state::<DaemonHandle>().inner().clone()
    }

    fn finishing(&self) -> &Finishing {
        &finishing::OF_THE_APP
    }

    fn asking(&self) -> &AtomicBool {
        &quit_question::OPEN
    }

    fn is_quitting(&self) -> bool {
        crate::is_quitting()
    }

    fn request_quit(&self) {
        crate::request_quit(self);
    }

    async fn ask(&self, title: &str, text: &str, buttons: &[&str]) -> Option<String> {
        let label = |n: usize| buttons.get(n).copied().unwrap_or_default().to_string();
        let buttons = match buttons.len() {
            2 => MessageDialogButtons::OkCancelCustom(label(0), label(1)),
            _ => MessageDialogButtons::YesNoCancelCustom(label(0), label(1), label(2)),
        };
        let (tell, answer) = tokio::sync::oneshot::channel();
        self.dialog()
            .message(text)
            .title(title)
            .kind(MessageDialogKind::Warning)
            .buttons(buttons)
            .show_with_result(move |result| {
                let _ = tell.send(result);
            });
        match answer.await {
            Ok(MessageDialogResult::Custom(label)) => Some(label),
            _ => None,
        }
    }

    async fn has_tray(&self) -> bool {
        let app = self.clone();
        let shown = tokio::task::spawn_blocking(move || tray::is_shown(&app)).await;
        shown.unwrap_or(false)
    }

    fn set_quit_label(&self, finishing: Option<usize>) {
        tray::set_quit_label(self, finishing);
    }

    fn windows(&self) -> usize {
        viewer_window_count(self.webview_windows().keys().map(String::as_str))
    }

    fn a_window_is_open(&self) -> bool {
        let windows = self.webview_windows();
        background::one_is_open(windows.iter().map(|(label, window)| {
            let visible = window.is_visible().unwrap_or(true);
            (label.as_str(), visible)
        }))
    }

    fn show_a_window(&self) {
        crate::show_any_window(self);
    }

    fn put_windows_away(&self, with_tray: bool) {
        for (label, window) in self.webview_windows() {
            if label == quick_entry::WINDOW_LABEL {
                continue;
            }
            let gone = if with_tray {
                window.hide()
            } else if window.is_visible().unwrap_or(true) {
                window.minimize()
            } else {
                // Restarted by an update: only a window that is shown gets a
                // place in the task bar.
                webview_watch::before_it_is_shown(self);
                window.show().and_then(|()| window.minimize())
            };
            if let Err(e) = gone {
                log::warn!("could not put the window {label} away: {e}");
            }
        }
        crate::emit_window_visibility(self, false);
    }

    fn show_dock_icon(&self, shown: bool) {
        finishing::show_dock_icon(self, shown);
    }
}
