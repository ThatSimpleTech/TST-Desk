//! Quit, "Keep working" and an update as a whole (TD-5603), with an app that
//! has no windows ([`App`]) and an engine that is a process of the test.

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use crate::daemon::stand_in::{connected, last, until, Folder, Told, ENGINE};
use crate::daemon::DaemonHandle;
use crate::finishing::{self, Finishing};
use crate::host::Host;
use crate::{background, quit_question};

/// The app of a test: one window, a tray, and a person who answers.
#[derive(Clone)]
pub(crate) struct App(Arc<Of>);

pub(crate) struct Of {
    daemon: DaemonHandle,
    finishing: Finishing,
    asking: AtomicBool,
    quitting: AtomicBool,
    /// What the person presses in the next question; empty closes it.
    pub(crate) answer: Mutex<&'static str>,
    /// The texts of the questions.
    pub(crate) asked: Mutex<Vec<String>>,
    /// One that a person can see.
    tray: AtomicBool,
    label: Mutex<Option<usize>>,
    windows: AtomicUsize,
    in_sight: AtomicBool,
}

impl std::ops::Deref for App {
    type Target = Of;
    fn deref(&self) -> &Of {
        &self.0
    }
}

impl App {
    pub(crate) fn new(daemon: DaemonHandle, answer: &'static str) -> Self {
        Self(Arc::new(Of {
            daemon,
            finishing: Finishing::new(Duration::from_millis(100)),
            asking: AtomicBool::new(false),
            quitting: AtomicBool::new(false),
            answer: Mutex::new(answer),
            asked: Mutex::default(),
            tray: AtomicBool::new(true),
            label: Mutex::default(),
            windows: AtomicUsize::new(1),
            in_sight: AtomicBool::new(true),
        }))
    }

    fn label(&self) -> Option<usize> {
        *self.label.lock().unwrap()
    }

    fn windows_gone(&self) -> bool {
        !self.in_sight.load(Ordering::SeqCst)
    }
}

impl Host for App {
    fn daemon(&self) -> DaemonHandle {
        self.daemon.clone()
    }

    fn finishing(&self) -> &Finishing {
        &self.finishing
    }

    fn asking(&self) -> &AtomicBool {
        &self.asking
    }

    fn is_quitting(&self) -> bool {
        self.quitting.load(Ordering::SeqCst)
    }

    fn request_quit(&self) {
        self.quitting.store(true, Ordering::SeqCst);
        self.daemon.request_shutdown();
    }

    async fn ask(&self, _title: &str, text: &str, buttons: &[&str]) -> Option<String> {
        self.asked.lock().unwrap().push(text.to_string());
        let answer = *self.answer.lock().unwrap();
        if answer.is_empty() {
            return None;
        }
        assert!(buttons.contains(&answer), "no {answer} in {buttons:?}");
        Some(answer.into())
    }

    async fn has_tray(&self) -> bool {
        self.tray.load(Ordering::SeqCst)
    }

    fn set_quit_label(&self, finishing: Option<usize>) {
        *self.label.lock().unwrap() = finishing;
    }

    fn windows(&self) -> usize {
        self.windows.load(Ordering::SeqCst)
    }

    fn a_window_is_open(&self) -> bool {
        self.windows() > 0 && self.in_sight.load(Ordering::SeqCst)
    }

    fn show_a_window(&self) {
        finishing::window_shown(self);
        self.windows.store(1, Ordering::SeqCst);
        self.in_sight.store(true, Ordering::SeqCst);
    }

    fn put_windows_away(&self, _with_tray: bool) {
        self.in_sight.store(false, Ordering::SeqCst);
    }

    fn show_dock_icon(&self, _shown: bool) {}
}

async fn app(folder: &Folder, answer: &'static str) -> (App, Told) {
    let (window, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    (App::new(window, answer), told)
}

async fn closed(app: &App) {
    until("the app quits", || app.is_quitting()).await;
    app.daemon.wait_for_done().await;
}

const KEEP: &str = "Keep working";
const STOP: &str = "Stop everything and quit";

#[tokio::test]
async fn keep_working_lets_the_agents_finish_and_then_quits() {
    let folder = Folder::new();
    folder.write("work", "2");
    let (app, _) = app(&folder, KEEP).await;
    quit_question::quit(&app);
    until("the tray says what is at work", || app.label() == Some(2)).await;
    assert_eq!(app.asked.lock().unwrap().len(), 1);
    assert!(app.windows_gone() && app.finishing.is_on());

    folder.write("work", "1");
    until("the tray follows", || app.label() == Some(1)).await;
    tokio::time::sleep(Duration::from_secs(1)).await;
    assert!(!app.is_quitting() && folder.heard("shutdown").is_empty());

    folder.write("work", "0");
    closed(&app).await;
    let asked = folder.heard("shutdown");
    assert_eq!(asked.len(), 1);
    assert!(asked[0].get("stop_work").is_none());
}

/// The app said "the agents are done" while a chat waited for its server.
#[tokio::test]
async fn keep_working_waits_for_a_chat_whose_model_server_is_away() {
    let folder = Folder::new();
    folder.write("work", "1");
    let (app, _) = app(&folder, KEEP).await;
    quit_question::quit(&app);
    until("it keeps working", || app.label() == Some(1)).await;
    folder.write("waiting", "1");
    folder.write("work", "0");
    tokio::time::sleep(Duration::from_secs(1)).await;
    assert!(!app.is_quitting(), "it was left unfinished");
    assert_eq!(app.label(), Some(1));
    folder.write("waiting", "0");
    closed(&app).await;
}

#[tokio::test]
async fn stop_everything_and_quit_ends_the_work_for_good() {
    for finishing_first in [false, true] {
        let folder = Folder::new();
        folder.write("work", "1");
        let answer = if finishing_first { KEEP } else { STOP };
        let (app, _) = app(&folder, answer).await;
        quit_question::quit(&app);
        if finishing_first {
            until("it keeps working", || app.label() == Some(1)).await;
            // The line in the tray then says so.
            quit_question::stop_and_quit(&app);
        }
        closed(&app).await;
        assert_eq!(folder.heard("shutdown")[0]["stop_work"], true);
    }
}

#[tokio::test]
async fn cancel_changes_nothing_and_shows_a_window_that_was_closed_for_it() {
    for closed in [false, true] {
        let folder = Folder::new();
        folder.write("work", "1");
        let (app, _) = app(&folder, "").await;
        app.windows.store(usize::from(!closed), Ordering::SeqCst);
        quit_question::quit(&app);
        let asking = || !app.asked.lock().unwrap().is_empty();
        until("the question", asking).await;
        until("its answer", || !app.asking.load(Ordering::SeqCst)).await;
        until("a window", || app.windows() == 1).await;
        tokio::time::sleep(Duration::from_millis(300)).await;
        assert!(!app.is_quitting() && !app.finishing.is_wanted());
        assert!(folder.heard("shutdown").is_empty());
        app.daemon.request_shutdown();
        app.daemon.wait_for_done().await;
    }
}

/// Quit after three seconds without a word: what the engine was doing ended
/// unasked (TD-5611).
#[tokio::test]
async fn an_engine_that_says_nothing_may_be_at_work() {
    for everything in [false, true] {
        let folder = Folder::new();
        folder.write("work", "1");
        folder.write("silent", "");
        let (app, _) = app(&folder, "").await;
        match everything {
            true => quit_question::stop_everything(&app),
            false => quit_question::quit(&app),
        }
        let answered = || !app.asking.load(Ordering::SeqCst);
        until("it looks", || !folder.heard("list_sessions").is_empty()).await;
        until("it has asked", || answered() || app.is_quitting()).await;
        assert!(!app.is_quitting(), "the work was cut off unasked");
        let asked = app.asked.lock().unwrap().clone();
        assert_eq!(asked.len(), 1);
        assert!(asked[0].contains("may still be working"), "{}", asked[0]);
        assert!(folder.heard("shutdown").is_empty());
        app.daemon.request_shutdown();
        app.daemon.wait_for_done().await;
    }
}

/// "Stop everything" in the settings says it also when nothing is at work: a
/// turn may wait for its server, and it goes on after the next start.
#[tokio::test]
async fn nothing_is_asked_when_nothing_works() {
    for everything in [false, true] {
        let folder = Folder::new();
        let (app, _) = app(&folder, KEEP).await;
        match everything {
            true => quit_question::stop_everything(&app),
            false => quit_question::quit(&app),
        }
        closed(&app).await;
        assert!(app.asked.lock().unwrap().is_empty());
        let asked = folder.heard("shutdown");
        assert_eq!(asked[0]["stop_work"] == true, everything);
    }
}

#[tokio::test]
async fn showing_a_window_ends_keep_working() {
    let folder = Folder::new();
    folder.write("work", "1");
    let (app, _) = app(&folder, KEEP).await;
    quit_question::quit(&app);
    until("it keeps working", || app.label() == Some(1)).await;
    app.show_a_window();
    assert_eq!(app.label(), None);
    assert!(!app.finishing.is_on() && !app.finishing.is_wanted());
    folder.write("work", "0");
    tokio::time::sleep(Duration::from_secs(1)).await;
    assert!(!app.is_quitting(), "with a window open");
    assert_eq!(app.label(), None);
    quit_question::quit(&app);
    closed(&app).await;
}

/// The question said that the windows close.
#[tokio::test]
async fn without_a_tray_the_question_says_that_the_window_is_minimised() {
    let folder = Folder::new();
    folder.write("work", "1");
    let (app, _) = app(&folder, "").await;
    for (tray, says) in [(true, "closes the window"), (false, "minimises the window")] {
        app.tray.store(tray, Ordering::SeqCst);
        app.asked.lock().unwrap().clear();
        quit_question::quit(&app);
        until("the question", || !app.asked.lock().unwrap().is_empty()).await;
        until("its answer", || !app.asking.load(Ordering::SeqCst)).await;
        let asked = app.asked.lock().unwrap()[0].clone();
        assert!(asked.contains(says), "{asked}");
    }
    app.daemon.request_shutdown();
    app.daemon.wait_for_done().await;
}

/// The tray went on saying "Working: 1 chat" and nothing worked: no window, no
/// word. The window says that the engine is not running, and has the button.
#[tokio::test]
async fn keep_working_shows_a_window_when_the_engine_does_not_come_back() {
    let folder = Folder::new();
    folder.write("work", "1");
    let run = r#"[ -e "$4/broken" ] && exit 1; exec python3 "$0" "$@""#;
    let (window, told) = folder.window_with(&["sh", "-c", run, ENGINE, "0.0.1"]);
    until("connected", || connected(&told) == 1).await;
    let app = App::new(window, KEEP);
    quit_question::quit(&app);
    until("it keeps working", || app.label() == Some(1)).await;

    folder.write("broken", "");
    let pid = app.daemon.child_pid().unwrap();
    // SAFETY: a signal to a process this test started.
    unsafe { libc::kill(pid as i32, libc::SIGKILL) };
    until("the engine is down", || last(&told)["restart"] == 1).await;
    // One that is started again goes on with the work, out of sight.
    assert!(app.windows_gone());
    until("a window", || !app.windows_gone()).await;
    assert_eq!(last(&told)["restart"], 4);
    assert_eq!(app.label(), None);
    assert!(!app.is_quitting());
    app.daemon.request_shutdown();
    app.daemon.wait_for_done().await;
}

/// The next app didn't know that it was to quit when the agents are done: it
/// stayed, with its engine and without a window.
#[tokio::test]
async fn an_update_hands_keep_working_on() {
    let folder = Folder::new();
    folder.write("work", "1");
    let (app, _) = app(&folder, KEEP).await;
    assert!(background::again(&app).is_empty());
    quit_question::quit(&app);
    // From the first moment on, not only once the windows have settled.
    until("the windows go", || app.finishing.is_wanted()).await;
    assert!(!app.finishing.is_on());
    let again = background::again(&app);
    assert_eq!(again, ["--background", "--keep-working"]);
    until("it keeps working", || app.label() == Some(1)).await;
    assert_eq!(background::again(&app), again);
    app.show_a_window();
    assert!(background::again(&app).is_empty());
    app.put_windows_away(true);
    assert_eq!(background::again(&app), ["--background"]);
    app.daemon.request_shutdown();
    app.daemon.wait_for_done().await;
}
