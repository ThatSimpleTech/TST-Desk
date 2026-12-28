//! Quit and "Restart to update" ask first while agents work (TD-5583).
//!
//! Both ended the engine, and every running turn with it, without a word.
//! The question is a native dialog: Quit also comes from the tray and the
//! menu, when no window is open.

use std::sync::atomic::{AtomicBool, Ordering};

use tauri::{AppHandle, Manager};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};

use crate::daemon::coworker::viewer_window_count;
use crate::daemon::DaemonHandle;

/// One question at a time: a second Quit while it is open adds none.
static OPEN: AtomicBool = AtomicBool::new(false);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Leaving {
    Quit,
    Update,
}

#[derive(Debug, PartialEq, Eq)]
struct Question {
    title: &'static str,
    text: String,
    go: &'static str,
}

const STAY: &str = "Keep working";

/// `None` when nothing would be lost.
fn question(leaving: Leaving, working: Option<usize>) -> Option<Question> {
    let (title, verb, go) = match leaving {
        Leaving::Quit => ("Quit TST Desk?", "Quitting", "Stop and quit"),
        Leaving::Update => ("Restart to update?", "Restarting", "Stop and update"),
    };
    let text = match working.filter(|n| *n > 0)? {
        1 => format!("An agent is still working. {verb} stops it."),
        n => format!("{n} agents are still working. {verb} stops them."),
    };
    Some(Question { title, text, go })
}

/// Whether to go ahead: true at once when no agent is at work, else what the
/// person answers. False while a question is open already.
pub(crate) async fn may_leave(app: &AppHandle, leaving: Leaving) -> bool {
    if OPEN.swap(true, Ordering::SeqCst) {
        return false;
    }
    let daemon = app.state::<DaemonHandle>().inner().clone();
    let go = match question(leaving, daemon.work_at_stake().await) {
        Some(question) => ask(app, question).await,
        None => true,
    };
    OPEN.store(false, Ordering::SeqCst);
    go
}

async fn ask(app: &AppHandle, question: Question) -> bool {
    log::info!("{} {}", question.title, question.text);
    let (tell, answer) = tokio::sync::oneshot::channel();
    app.dialog()
        .message(question.text)
        .title(question.title)
        .kind(MessageDialogKind::Warning)
        .buttons(MessageDialogButtons::OkCancelCustom(
            question.go.into(),
            STAY.into(),
        ))
        .show(move |go| {
            let _ = tell.send(go);
        });
    let go = answer.await.unwrap_or(false);
    log::info!("the person chose {}", if go { question.go } else { STAY });
    go
}

/// Quit as a person asks for it: window, menu, tray, palette.
pub(crate) fn quit(app: &AppHandle) {
    if crate::is_quitting() {
        crate::request_quit(app);
        return;
    }
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        if may_leave(&app, Leaving::Quit).await {
            crate::request_quit(&app);
        } else if viewer_window_count(app.webview_windows().keys().map(String::as_str)) == 0 {
            // The last window was closed for this: the work goes on, and
            // without a tray nothing else would show it.
            crate::show_any_window(&app);
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn asks_only_while_agents_work() {
        assert_eq!(question(Leaving::Quit, None), None);
        assert_eq!(question(Leaving::Quit, Some(0)), None);
        assert_eq!(question(Leaving::Update, Some(0)), None);
    }

    #[test]
    fn says_how_many_and_what_happens_to_them() {
        let one = question(Leaving::Quit, Some(1)).unwrap();
        assert_eq!(one.title, "Quit TST Desk?");
        assert_eq!(one.text, "An agent is still working. Quitting stops it.");
        assert_eq!(one.go, "Stop and quit");
        let two = question(Leaving::Update, Some(2)).unwrap();
        assert_eq!(two.title, "Restart to update?");
        assert_eq!(
            two.text,
            "2 agents are still working. Restarting stops them."
        );
        assert_eq!(two.go, "Stop and update");
    }
}
