//! When an update restarts the app (TD-5603), with an app and an engine of
//! the test ([`crate::host_tests`]).

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use super::restart::{restart, Install, Wait};
use super::Updater;
use crate::daemon::stand_in::{connected, send_a_message, until, Folder, ENGINE};
use crate::host::Host;
use crate::host_tests::App;

#[derive(Clone)]
struct Update {
    app: App,
    wait: Wait,
    /// What the windows were told: does it wait?
    told: Arc<Mutex<Vec<bool>>>,
    /// The arguments of each installation that was started.
    installed: Arc<Mutex<Vec<Vec<&'static str>>>>,
    fails: Arc<AtomicBool>,
    tried: Arc<AtomicUsize>,
}

impl Update {
    fn new(app: App) -> Self {
        Self {
            app,
            wait: Wait::default(),
            told: Arc::default(),
            installed: Arc::default(),
            fails: Arc::default(),
            tried: Arc::default(),
        }
    }

    fn told(&self) -> Vec<bool> {
        self.told.lock().unwrap().clone()
    }

    fn installed(&self) -> usize {
        self.installed.lock().unwrap().len()
    }
}

impl Install for Update {
    type App = App;

    fn app(&self) -> &App {
        &self.app
    }

    fn wait(&self) -> &Wait {
        &self.wait
    }

    fn tell(&self) {
        self.told.lock().unwrap().push(self.wait.is_on());
    }

    async fn install(&self, arguments: Vec<&'static str>) -> Result<(), String> {
        self.tried.fetch_add(1, Ordering::SeqCst);
        if self.fails.load(Ordering::SeqCst) {
            return Err("the checksum differs".into());
        }
        self.installed.lock().unwrap().push(arguments);
        self.app.request_quit();
        Ok(())
    }
}

/// An engine of *version* with a chat in the middle of a step.
async fn update(folder: &Folder, version: &str, answer: &'static str) -> Update {
    folder.write("work", "1");
    folder.write("step", "npm test");
    let (window, told) = folder.window_with(&["python3", ENGINE, version]);
    until("connected", || connected(&told) == 1).await;
    Update::new(App::new(window, answer))
}

fn the_step_ends(folder: &Folder) {
    std::fs::remove_file(folder.0.join("step")).unwrap();
}

async fn quits(update: &Update) {
    let daemon = update.app.daemon();
    if !update.app.is_quitting() {
        daemon.request_shutdown();
    }
    daemon.wait_for_done().await;
}

const V: &str = "0.5.20";

#[tokio::test]
async fn an_update_waits_for_the_step_and_asks_nothing() {
    let folder = Folder::new();
    let update = update(&folder, V, "").await;
    restart(&update, false).await.unwrap();
    assert_eq!(update.told(), [true]);
    tokio::time::sleep(Duration::from_secs(1)).await;
    assert_eq!(update.installed(), 0, "in the middle of a step");
    the_step_ends(&folder);
    until("the restart", || update.installed() == 1).await;
    assert_eq!(update.told(), [true, false]);
    assert!(update.app.asked.lock().unwrap().is_empty());
    // A window is open.
    assert!(update.installed.lock().unwrap()[0].is_empty());
    quits(&update).await;
}

/// The engine of either kind says nothing for three seconds (TD-5611).
#[tokio::test]
async fn an_update_asks_when_the_engine_says_nothing() {
    for version in [V, "-"] {
        for (answer, installed) in [("Keep working", 0), ("Stop and update", 1)] {
            let folder = Folder::new();
            let update = update(&folder, version, answer).await;
            folder.write("silent", "");
            restart(&update, false).await.unwrap();
            assert_eq!(update.app.asked.lock().unwrap().len(), 1, "{version}");
            assert_eq!(update.installed(), installed, "{version} {answer}");
            assert!(
                !update.wait.is_on(),
                "it waits for an engine that is silent"
            );
            quits(&update).await;
        }
    }
}

/// A double click on "Restart to update": the second press was one on
/// "Restart now", which stood there by then.
#[tokio::test]
async fn only_restart_now_cuts_a_step_off() {
    let folder = Folder::new();
    let update = update(&folder, V, "").await;
    let (one, two) = tokio::join!(restart(&update, false), restart(&update, false));
    assert!(one.is_ok() && two.is_ok());
    restart(&update, false).await.unwrap();
    tokio::time::sleep(Duration::from_secs(1)).await;
    assert_eq!(update.installed(), 0, "the step was cut off");
    assert_eq!(update.told(), [true]);

    restart(&update, true).await.unwrap();
    until("the restart", || update.installed() == 1).await;
    assert!(folder.0.join("step").exists());
    quits(&update).await;
}

#[tokio::test]
async fn later_lets_the_agents_go_on_until_it_is_asked_for_again() {
    let folder = Folder::new();
    let update = update(&folder, V, "").await;
    restart(&update, false).await.unwrap();
    until("the engine holds", || !folder.heard("drain").is_empty()).await;
    update.wait.end(false);
    until("the windows know", || update.told() == [true, false]).await;
    until("it is released", || {
        let last = folder.heard("drain").pop().unwrap();
        last["timeout_s"] == 0 && last["hold_s"] == 0
    })
    .await;
    // The stand-in's first drain ends with the step.
    the_step_ends(&folder);
    tokio::time::sleep(Duration::from_secs(1)).await;
    assert_eq!(update.tried.load(Ordering::SeqCst), 0);
    restart(&update, false).await.unwrap();
    until("the restart", || update.installed() == 1).await;
    quits(&update).await;
}

/// An engine from before TD-5603 can't stop a turn and go on with it.
#[tokio::test]
async fn an_update_asks_when_the_work_would_be_lost() {
    for (answer, installed) in [("Keep working", 0), ("Stop and update", 1)] {
        let folder = Folder::new();
        let update = update(&folder, "-", answer).await;
        restart(&update, false).await.unwrap();
        assert_eq!(update.app.asked.lock().unwrap().len(), 1);
        assert_eq!(update.installed(), installed, "{answer}");
        assert!(update.told().is_empty() && !update.wait.is_on());
        if installed == 0 {
            restart(&update, false).await.unwrap();
            assert_eq!(update.app.asked.lock().unwrap().len(), 2);
        }
        quits(&update).await;
    }
}

/// Its download was damaged, say. The agents were held, and go on.
#[tokio::test]
async fn an_update_that_fails_lets_the_agents_go_on() {
    let folder = Folder::new();
    let update = update(&folder, V, "").await;
    update.fails.store(true, Ordering::SeqCst);
    the_step_ends(&folder);
    restart(&update, false).await.unwrap();
    until("it was tried", || update.tried.load(Ordering::SeqCst) == 1).await;
    let daemon = update.app.daemon();
    until("it is released", || folder.heard("drain").len() == 2).await;
    assert_eq!(send_a_message(&daemon).await["type"], "taken");
    update.fails.store(false, Ordering::SeqCst);
    until("it can be tried again", || !update.wait.is_on()).await;
    tokio::time::sleep(Duration::from_millis(300)).await;
    restart(&update, false).await.unwrap();
    until("the restart", || update.installed() == 1).await;
    quits(&update).await;
}

/// The check that runs every four hours took "Restart now" away.
#[test]
fn a_check_changes_nothing_of_the_wait() {
    let updater = Updater::new("0.5.20".into(), true);
    let mut status = updater.snapshot();
    assert!(!status.waiting);
    status.phase = "ready".into();
    let _decided = updater.wait.hold();
    let (now, before) = updater.note(status);
    assert!(now.waiting && updater.snapshot().waiting);
    assert_eq!((now.phase.as_str(), before.as_str()), ("ready", "idle"));
}
