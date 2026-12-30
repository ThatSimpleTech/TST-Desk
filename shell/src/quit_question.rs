//! Quit asks first while agents work (TD-5583, TD-5603), and so does an
//! update that would cut their work off.
//!
//! Quit has three answers: the agents finish without a window ([`finishing`]),
//! everything ends, or nothing happens. The question is a native dialog: Quit
//! also comes from the tray and the menu, when no window is open.

use std::sync::atomic::{AtomicBool, Ordering};

use crate::daemon::AtStake;
use crate::finishing;
use crate::host::Host;

/// One question at a time: a second Quit while it is open adds none.
pub(crate) static OPEN: AtomicBool = AtomicBool::new(false);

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

fn still_working(work: AtStake) -> Option<String> {
    match work {
        AtStake::Agents(0) => None,
        AtStake::Agents(1) => Some("An agent is still working.".into()),
        AtStake::Agents(n) => Some(format!("{n} agents are still working.")),
        AtStake::Unknown => {
            Some("The engine doesn't answer. Agents may still be working.".into())
        }
    }
}

/// `None` when nothing is at work. *jobs*: what is scheduled. Without a tray
/// "Keep working" leaves the windows in the task bar ([`finishing`]).
fn quit_text(work: AtStake, jobs: &[String], with_tray: bool) -> Option<String> {
    let mut text = still_working(work)?;
    let puts_away = if with_tray { "closes" } else { "minimises" };
    text.push_str(&match work {
        AtStake::Agents(1) => format!(" Keep working {puts_away} the window and quits when it is done."),
        _ => format!(" Keep working {puts_away} the windows and quits when they are done."),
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
fn update_text(work: AtStake) -> Option<String> {
    let text = still_working(work)?;
    let them = match work {
        AtStake::Agents(1) => "it",
        _ => "them",
    };
    Some(format!("{text} Restarting stops {them}."))
}

async fn ask<H: Host>(host: &H, title: &str, text: &str, buttons: &[&str]) -> Option<String> {
    log::info!("{title} {text}");
    let label = host.ask(title, text, buttons).await;
    log::info!("the person chose {}", label.as_deref().unwrap_or(CANCEL));
    label
}

/// Whether to restart for an update that would cut *work* off: true at once when
/// no agent is at work, else what the person answers. False while a question is
/// open already.
pub(crate) async fn may_update<H: Host>(host: &H, work: AtStake) -> bool {
    if host.asking().swap(true, Ordering::SeqCst) {
        return false;
    }
    let go = match update_text(work) {
        Some(text) => {
            let answer = ask(host, "Restart to update?", &text, &[UPDATE, KEEP]).await;
            answer.as_deref() == Some(UPDATE)
        }
        None => true,
    };
    host.asking().store(false, Ordering::SeqCst);
    go
}

async fn how_to_leave<H: Host>(host: &H) -> Leave {
    let daemon = host.daemon();
    let work = daemon.work_at_stake().await;
    let jobs = match work {
        AtStake::Agents(0) => return Leave::Now,
        AtStake::Agents(_) => daemon.scheduled_jobs().await,
        // It would not name them either.
        AtStake::Unknown => Vec::new(),
    };
    let Some(text) = quit_text(work, &jobs, host.has_tray().await) else {
        return Leave::Now;
    };
    let answer = ask(host, "Quit TST Desk?", &text, &[KEEP, STOP, CANCEL]).await;
    match answer.as_deref() {
        Some(KEEP) => Leave::WhenDone,
        Some(STOP) => Leave::StopEverything,
        _ => Leave::Stay,
    }
}

/// Quit as a person asks for it: window, menu, tray, palette.
pub(crate) fn quit<H: Host>(host: &H) {
    tauri::async_runtime::spawn(leave(host.clone(), false));
}

/// "Stop everything and quit" in the settings: asks as Quit does while agents
/// work, and nothing goes on after the next start.
pub(crate) fn stop_everything<H: Host>(host: &H) {
    tauri::async_runtime::spawn(leave(host.clone(), true));
}

/// Quits without a question, and what was at work ends for good.
pub(crate) fn stop_and_quit<H: Host>(host: &H) {
    host.daemon().stop_everything();
    host.request_quit();
}

async fn leave<H: Host>(host: H, everything: bool) {
    if host.is_quitting() {
        host.request_quit();
        return;
    }
    if host.asking().swap(true, Ordering::SeqCst) {
        return;
    }
    let leave = how_to_leave(&host).await;
    host.asking().store(false, Ordering::SeqCst);
    match leave {
        Leave::Now if everything => stop_and_quit(&host),
        Leave::Now => host.request_quit(),
        Leave::WhenDone => finishing::begin(&host),
        Leave::StopEverything => stop_and_quit(&host),
        // The last window was closed for this: the work goes on, and without
        // a tray nothing else would show it.
        Leave::Stay => {
            if host.windows() == 0 {
                host.show_a_window();
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use AtStake::{Agents, Unknown};

    #[test]
    fn asks_only_while_agents_work() {
        assert_eq!(quit_text(Agents(0), &[], true), None);
        assert_eq!(
            quit_text(Agents(0), &["Check the backups".into()], true),
            None
        );
        assert_eq!(update_text(Agents(0)), None);
    }

    #[test]
    fn says_how_many_and_what_happens_to_them() {
        assert_eq!(
            quit_text(Agents(1), &[], true).unwrap(),
            "An agent is still working. Keep working closes the window and quits when it is done."
        );
        assert_eq!(
            quit_text(Agents(2), &[], true).unwrap(),
            "2 agents are still working. \
             Keep working closes the windows and quits when they are done."
        );
        assert_eq!(
            update_text(Agents(2)).unwrap(),
            "2 agents are still working. Restarting stops them."
        );
        assert_eq!(
            update_text(Agents(1)).unwrap(),
            "An agent is still working. Restarting stops it."
        );
    }

    #[test]
    fn says_so_when_the_engine_does_not_answer() {
        assert_eq!(
            quit_text(Unknown, &[], true).unwrap(),
            "The engine doesn't answer. Agents may still be working. \
             Keep working closes the windows and quits when they are done."
        );
        assert_eq!(
            update_text(Unknown).unwrap(),
            "The engine doesn't answer. Agents may still be working. Restarting stops them."
        );
    }

    /// GNOME shows no tray icon without an extension: the windows stay in the
    /// task bar, and the question said that they close.
    #[test]
    fn says_that_the_windows_stay_when_there_is_no_tray() {
        assert_eq!(
            quit_text(Agents(1), &[], false).unwrap(),
            "An agent is still working. \
             Keep working minimises the window and quits when it is done."
        );
        assert_eq!(
            quit_text(Agents(2), &[], false).unwrap(),
            "2 agents are still working. \
             Keep working minimises the windows and quits when they are done."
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
            let text = quit_text(Agents(1), &jobs[..n], true).unwrap();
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
