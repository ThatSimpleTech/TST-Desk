//! Quit asks first while agents work (TD-5583, TD-5603), and so does an
//! update that would cut their work off.
//!
//! Quit has three answers: the agents finish without a window ([`finishing`]),
//! everything ends, or nothing happens. The question is a native dialog: Quit
//! also comes from the tray and the menu, when no window is open.

use std::sync::atomic::{AtomicBool, Ordering};

use tauri::{AppHandle, Manager};
use tauri_plugin_dialog::{
    DialogExt, MessageDialogButtons, MessageDialogKind, MessageDialogResult,
};

use crate::daemon::coworker::viewer_window_count;
use crate::daemon::DaemonHandle;
use crate::finishing;

/// One question at a time: a second Quit while it is open adds none.
static OPEN: AtomicBool = AtomicBool::new(false);

const KEEP: &str = "Keep working";
const STOP: &str = "Stop everything and quit";
const CANCEL: &str = "Cancel";
const UPDATE: &str = "Stop and update";
/// So many scheduled jobs are named, with so many letters of each.
const NAMED_JOBS: usize = 2;
const NAME_LETTERS: usize = 40;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Leave {
    /// Nothing is at work.
    Now,
    WhenDone,
    StopEverything,
    Stay,
}

fn still_working(working: Option<usize>) -> Option<String> {
    match working.filter(|n| *n > 0)? {
        1 => Some("An agent is still working.".into()),
        n => Some(format!("{n} agents are still working.")),
    }
}

/// `None` when nothing is at work. *jobs*: what is scheduled.
fn quit_text(working: Option<usize>, jobs: &[String]) -> Option<String> {
    let mut text = still_working(working)?;
    text.push_str(if working == Some(1) {
        " Keep working closes the window and quits when it is done."
    } else {
        " Keep working closes the windows and quits when they are done."
    });
    if !jobs.is_empty() {
        let mut names: Vec<String> = jobs.iter().take(NAMED_JOBS).map(|j| named(j)).collect();
        if jobs.len() > NAMED_JOBS {
            names.push(format!("{} more", jobs.len() - NAMED_JOBS));
        }
        let last = names.pop().unwrap_or_default();
        let names = match names.is_empty() {
            true => last,
            false => format!("{} and {last}", names.join(", ")),
        };
        text.push_str(&format!(
            "\n\nScheduled jobs don't run while TST Desk is not open: {names}."
        ));
    }
    Some(text)
}

fn named(job: &str) -> String {
    let line = job.trim().lines().next().unwrap_or_default();
    let short: String = line.chars().take(NAME_LETTERS).collect();
    let dots = if short.len() < line.len() { "…" } else { "" };
    format!("“{}{dots}”", short.trim_end())
}

/// `None` when an update cuts nothing off.
fn update_text(working: Option<usize>) -> Option<String> {
    let text = still_working(working)?;
    let them = if working == Some(1) { "it" } else { "them" };
    Some(format!("{text} Restarting stops {them}."))
}

/// Asks *question* unless one is open already. The label of the button.
async fn ask(
    app: &AppHandle,
    title: &str,
    text: String,
    buttons: MessageDialogButtons,
) -> Option<String> {
    log::info!("{title} {text}");
    let (tell, answer) = tokio::sync::oneshot::channel();
    app.dialog()
        .message(text)
        .title(title)
        .kind(MessageDialogKind::Warning)
        .buttons(buttons)
        .show_with_result(move |result| {
            let _ = tell.send(result);
        });
    let label = match answer.await {
        Ok(MessageDialogResult::Custom(label)) => Some(label),
        // The dialog was closed.
        _ => None,
    };
    log::info!("the person chose {}", label.as_deref().unwrap_or(CANCEL));
    label
}

/// Whether to restart for an update: true at once when no agent is at work,
/// else what the person answers. False while a question is open already.
pub(crate) async fn may_update(app: &AppHandle) -> bool {
    if OPEN.swap(true, Ordering::SeqCst) {
        return false;
    }
    let daemon = app.state::<DaemonHandle>().inner().clone();
    let go = match update_text(daemon.work_at_stake().await) {
        Some(text) => {
            let buttons = MessageDialogButtons::OkCancelCustom(UPDATE.into(), KEEP.into());
            let answer = ask(app, "Restart to update?", text, buttons).await;
            answer.as_deref() == Some(UPDATE)
        }
        None => true,
    };
    OPEN.store(false, Ordering::SeqCst);
    go
}

async fn how_to_leave(app: &AppHandle) -> Leave {
    let daemon = app.state::<DaemonHandle>().inner().clone();
    let working = daemon.work_at_stake().await;
    if still_working(working).is_none() {
        return Leave::Now;
    }
    let jobs = daemon.scheduled_jobs().await;
    let Some(text) = quit_text(working, &jobs) else {
        return Leave::Now;
    };
    let buttons = MessageDialogButtons::YesNoCancelCustom(KEEP.into(), STOP.into(), CANCEL.into());
    match ask(app, "Quit TST Desk?", text, buttons).await.as_deref() {
        Some(KEEP) => Leave::WhenDone,
        Some(STOP) => Leave::StopEverything,
        _ => Leave::Stay,
    }
}

/// Quit as a person asks for it: window, menu, tray, palette.
pub(crate) fn quit(app: &AppHandle) {
    leave(app, false);
}

/// "Stop everything and quit" in the settings: asks as Quit does while agents
/// work, and nothing goes on after the next start.
pub(crate) fn stop_everything(app: &AppHandle) {
    leave(app, true);
}

fn leave(app: &AppHandle, everything: bool) {
    if crate::is_quitting() {
        crate::request_quit(app);
        return;
    }
    if OPEN.swap(true, Ordering::SeqCst) {
        return;
    }
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let leave = how_to_leave(&app).await;
        OPEN.store(false, Ordering::SeqCst);
        match leave {
            Leave::Now if everything => crate::stop_and_quit(&app),
            Leave::Now => crate::request_quit(&app),
            Leave::WhenDone => finishing::begin(&app),
            Leave::StopEverything => crate::stop_and_quit(&app),
            // The last window was closed for this: the work goes on, and
            // without a tray nothing else would show it.
            Leave::Stay => {
                let windows = app.webview_windows();
                if viewer_window_count(windows.keys().map(String::as_str)) == 0 {
                    crate::show_any_window(&app);
                }
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn asks_only_while_agents_work() {
        assert_eq!(quit_text(None, &[]), None);
        assert_eq!(quit_text(Some(0), &["Check the backups".into()]), None);
        assert_eq!(update_text(Some(0)), None);
    }

    #[test]
    fn says_how_many_and_what_happens_to_them() {
        assert_eq!(
            quit_text(Some(1), &[]).unwrap(),
            "An agent is still working. Keep working closes the window and quits when it is done."
        );
        assert_eq!(
            quit_text(Some(2), &[]).unwrap(),
            "2 agents are still working. \
             Keep working closes the windows and quits when they are done."
        );
        assert_eq!(
            update_text(Some(2)).unwrap(),
            "2 agents are still working. Restarting stops them."
        );
        assert_eq!(
            update_text(Some(1)).unwrap(),
            "An agent is still working. Restarting stops it."
        );
    }

    #[test]
    fn names_the_scheduled_jobs_that_wait_until_the_app_is_open_again() {
        let jobs: Vec<String> = [
            "Check the backups",
            "Read my mail and write down what I have to answer\nBe short.",
            "a",
            "b",
        ]
        .map(String::from)
        .to_vec();
        let line = |n: usize| {
            let text = quit_text(Some(1), &jobs[..n]).unwrap();
            text.split_once("\n\n").unwrap().1.to_string()
        };
        let start = "Scheduled jobs don't run while TST Desk is not open:";
        assert_eq!(line(1), format!("{start} “Check the backups”."));
        assert_eq!(
            line(4),
            format!(
                "{start} “Check the backups”, “Read my mail and write down what I have…” and 2 more."
            )
        );
    }
}
