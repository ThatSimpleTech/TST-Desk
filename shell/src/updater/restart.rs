//! When an update restarts the app (TD-5603).
//!
//! The agents stop before their next model call and go on after the restart,
//! so nothing is lost and nobody is asked. Until then the person can restart
//! at once, which cuts the step off, or let the agents go on: "Later". An
//! engine that can't do that is asked about first ([`quit_question`]).

use std::future::Future;
use std::sync::{Arc, Mutex};

use tokio::sync::oneshot;

use crate::daemon::{AtStake, DaemonHandle};
use crate::host::Host;
use crate::{background, quit_question};

/// What the updater does for it.
pub(super) trait Install: Clone + Send + Sync + 'static {
    type App: Host;
    fn app(&self) -> &Self::App;
    fn wait(&self) -> &Wait;
    /// Tells the windows whether the restart waits.
    fn tell(&self);
    /// Starts the installer and quits. It opens the app with *arguments*.
    fn install(
        &self,
        arguments: Vec<&'static str>,
    ) -> impl Future<Output = Result<(), String>> + Send;
}

#[derive(Default)]
enum State {
    #[default]
    NotAsked,
    /// Under way: a second press adds none.
    Asked,
    /// For a step. True restarts now, false not at all.
    Waits(oneshot::Sender<bool>),
}

/// The restart that the person asked for.
#[derive(Clone, Default)]
pub(super) struct Wait(Arc<Mutex<State>>);

impl Wait {
    fn lock(&self) -> std::sync::MutexGuard<'_, State> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Whether it waits for a step.
    pub(super) fn is_on(&self) -> bool {
        matches!(*self.lock(), State::Waits(_))
    }

    /// Ends the wait, if there is one: true restarts now, false not at all.
    pub(super) fn end(&self, restart: bool) {
        let mut state = self.lock();
        if matches!(*state, State::Waits(_)) {
            if let State::Waits(tell) = std::mem::replace(&mut *state, State::Asked) {
                let _ = tell.send(restart);
            }
        }
    }

    /// False when a restart was asked for already.
    fn begin(&self) -> bool {
        let mut state = self.lock();
        let first = matches!(*state, State::NotAsked);
        if first {
            *state = State::Asked;
        }
        first
    }

    pub(super) fn hold(&self) -> oneshot::Receiver<bool> {
        let (tell, told) = oneshot::channel();
        *self.lock() = State::Waits(tell);
        told
    }

    fn set(&self, state: State) {
        *self.lock() = state;
    }
}

/// *now*: "Restart now" was pressed. Without it a second press never cuts a
/// step off: "Restart now" stands where "Restart to update" was.
pub(super) async fn restart<I: Install>(update: &I, now: bool) -> Result<(), String> {
    if !update.wait().begin() {
        if now {
            update.wait().end(true);
        }
        return Ok(());
    }
    let daemon = update.app().daemon();
    let work = daemon.work_at_stake().await;
    let go = match work {
        AtStake::Agents(0) if daemon.stops_between_steps() => true,
        AtStake::Agents(_) if daemon.stops_between_steps() => {
            wait_for_the_step(update, daemon);
            return Ok(());
        }
        // An engine that doesn't answer doesn't say when its step is done.
        _ => quit_question::may_update(update.app(), work).await,
    };
    let installed = if go { install(update).await } else { Ok(()) };
    if !go || installed.is_err() {
        update.wait().set(State::NotAsked);
    }
    installed
}

fn wait_for_the_step<I: Install>(update: &I, daemon: DaemonHandle) {
    let decided = update.wait().hold();
    update.tell();
    let update = update.clone();
    tauri::async_runtime::spawn(async move {
        log::info!("the update waits for the step that is running");
        let restart = tokio::select! {
            () = daemon.ready_to_restart() => true,
            restart = decided => restart.unwrap_or(false),
        };
        update.wait().set(State::Asked);
        update.tell();
        if !restart {
            log::info!("the update waits until it is asked for again");
        } else if let Err(e) = install(&update).await {
            log::warn!("the update was not started: {e}");
        } else {
            return;
        }
        daemon.go_on().await;
        update.wait().set(State::NotAsked);
    });
}

async fn install<I: Install>(update: &I) -> Result<(), String> {
    update.install(background::again(update.app())).await
}
