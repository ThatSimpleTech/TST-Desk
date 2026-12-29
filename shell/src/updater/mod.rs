//! Claude-style updater (TD-4837).
//!
//! A packaged release build checks GitHub on launch and every four hours.
//! The download is the platform asset from a `tstdesk-v*` release, and it
//! is installed only when `SHA256SUMS.txt` matches. Debug builds do not
//! poll: `tauri dev` would otherwise hit GitHub on every reload, and a
//! `target/` binary must not replace itself.
//!
//! A machine policy can turn the check off or keep the app on one release
//! line (`managed`, TD-5419).
//!
//! The request carries no install id. Apple signing is still deferred;
//! the checksum is the check the release notes already ask for.

mod apply;
mod drive;
#[cfg(test)]
mod engine_wait_test;
#[cfg(test)]
mod failed_update_test;
mod fetch;
mod managed;
mod managed_scan;
mod network;
mod plan;
mod stage;
#[cfg(test)]
mod two_windows_test;

use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_notification::NotificationExt;
use tauri_plugin_opener::OpenerExt;
use tokio::sync::oneshot;

use crate::daemon::DaemonHandle;
pub(crate) use apply::looks_like_dev_build;
use apply::{file_sha256, spawn_helper};
use managed::Managed;
use plan::{load_automatic, ChosenAsset, PackageKind};

pub struct UpdateMenu(pub tauri::menu::MenuItem<tauri::Wry>);

#[derive(Clone, Serialize)]
pub struct UpdateStatus {
    pub phase: String,
    pub current: String,
    pub latest: Option<String>,
    pub release_url: Option<String>,
    pub detail: String,
    pub automatic: bool,
    pub can_apply: bool,
    pub can_open_installer: bool,
    pub announce: bool,
    /// The person chose to restart, and the agents are in the middle of a step
    /// (TD-5603). It restarts by itself after it, or at once when asked again.
    pub waiting: bool,
}

#[derive(Clone)]
struct Pending {
    version: String,
    release_url: String,
    asset: ChosenAsset,
}

#[derive(Clone)]
struct Staged {
    version: String,
    release_url: String,
    kind: PackageKind,
    payload: PathBuf,
    sha256: String,
    prepared: PathBuf,
    dest: Option<PathBuf>,
    can_apply: bool,
    can_open_installer: bool,
}

struct Inner {
    busy: bool,
    status: UpdateStatus,
    pending: Option<Pending>,
    staged: Option<Staged>,
    /// What the last check says about a release the policy kept back.
    held: Option<String>,
    /// The install that failed just before this app opened.
    failed: Option<stage::Failure>,
    /// Ends the wait for a step: true restarts now, false not at all.
    decide: Option<oneshot::Sender<bool>>,
}

#[derive(Clone)]
pub struct Updater {
    inner: Arc<Mutex<Inner>>,
}

impl Updater {
    fn lock(&self) -> std::sync::MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn snapshot(&self) -> UpdateStatus {
        self.lock().status.clone()
    }

    fn from_app(app: &AppHandle) -> Self {
        app.state::<Updater>().inner.clone().into()
    }

    /// Reads the policy afresh and shows the preference as it now stands.
    fn refresh_policy(&self) -> Managed {
        let managed = managed::read();
        let automatic = effective_automatic(&managed);
        self.lock().status.automatic = automatic;
        managed
    }

    fn emit(&self, app: &AppHandle, mut status: UpdateStatus) {
        let prev = {
            let mut guard = self.lock();
            // A check may run meanwhile; the restart still waits.
            status.waiting = guard.decide.is_some();
            let prev = guard.status.phase.clone();
            guard.busy = status.phase == "checking" || status.phase == "downloading";
            guard.status = status.clone();
            prev
        };
        if status.phase == "ready" && prev != "ready" {
            let _ = app
                .notification()
                .builder()
                .title("Update ready")
                .body(&status.detail)
                .show();
        }
        if let Some(item) = app.try_state::<UpdateMenu>() {
            let label = if status.phase == "ready" && status.can_apply {
                "Restart to Update…"
            } else {
                "Check for Updates…"
            };
            let _ = item.0.set_text(label);
        }
        let _ = app.emit("update-status", &status);
    }

    fn base(&self) -> UpdateStatus {
        let cur = self.snapshot();
        UpdateStatus {
            phase: cur.phase,
            current: cur.current,
            latest: None,
            release_url: None,
            detail: String::new(),
            automatic: cur.automatic,
            can_apply: false,
            can_open_installer: false,
            announce: false,
            waiting: false,
        }
    }

    /// False when a check or download is already running.
    fn begin(&self, app: &AppHandle, interactive: bool) -> bool {
        let status = {
            let mut guard = self.lock();
            if guard.busy {
                return false;
            }
            guard.busy = true;
            guard.status.phase = "checking".into();
            guard.status.detail = "Checking GitHub releases…".into();
            guard.status.announce = interactive;
            guard.status.can_apply = false;
            guard.status.can_open_installer = false;
            guard.status.clone()
        };
        let _ = app.emit("update-status", &status);
        true
    }

    fn fail(&self, app: &AppHandle, interactive: bool, err: &str) {
        let mut status = self.base();
        status.phase = if interactive { "error" } else { "idle" }.into();
        status.detail = err.to_string();
        status.announce = interactive;
        self.emit(app, status);
    }

    /// An installer runs when this app has quit, so the next one tells how it
    /// went (TD-5583).
    fn tell_failure(&self, app: &AppHandle, failure: Option<stage::Failure>) {
        let current = self.snapshot().current;
        let Some(failure) = failure
            .filter(|f| plan::compare_versions(&current, &f.version) == std::cmp::Ordering::Less)
        else {
            return;
        };
        let detail = plan::install_failed_detail(&failure.version, &current, &failure.why);
        log::warn!("{detail}");
        self.lock().failed = Some(failure);
        self.fail(app, true, &detail);
    }

    /// The window shows only what is emitted, so a refused install says why
    /// in the status as well as in the command's error.
    fn allow_install(&self, app: &AppHandle, version: &str) -> Result<(), String> {
        match self.refresh_policy().install_refusal(version) {
            Some(refusal) => {
                self.fail(app, true, &refusal);
                Err(refusal)
            }
            None => Ok(()),
        }
    }

    pub async fn restart(&self, app: &AppHandle) -> Result<UpdateStatus, String> {
        let staged = self
            .lock()
            .staged
            .clone()
            .ok_or_else(|| "there is no update ready to install".to_string())?;
        if !staged.can_apply {
            return Err("this update opens in the system installer".into());
        }
        self.allow_install(app, &staged.version)?;
        if self.decide(true) {
            return Ok(self.snapshot());
        }
        let daemon = app.state::<DaemonHandle>().inner().clone();
        if daemon.stops_between_steps() {
            if daemon.work_at_stake().await.is_some_and(|n| n > 0) {
                self.wait_for_the_step(app, daemon, staged);
                return Ok(self.snapshot());
            }
        } else if !crate::quit_question::may_update(app).await {
            return Ok(self.snapshot());
        }
        self.install_and_quit(app, staged).await
    }

    /// Ends a wait for the agents' step, if there is one.
    fn decide(&self, restart: bool) -> bool {
        let decide = self.lock().decide.take();
        decide.is_some_and(|decide| decide.send(restart).is_ok())
    }

    /// The agents stop before their next model call and go on after the
    /// restart, so nothing is lost and nobody is asked. "Restart now" cuts the
    /// step off, and "Later" lets them go on.
    fn wait_for_the_step(&self, app: &AppHandle, daemon: DaemonHandle, staged: Staged) {
        let (decide, decided) = oneshot::channel();
        self.wait_for(app, Some(decide));
        let (updater, app) = (self.clone(), app.clone());
        tauri::async_runtime::spawn(async move {
            log::info!("the update waits for the step that is running");
            let restart = tokio::select! {
                () = daemon.ready_to_restart() => true,
                restart = decided => restart.unwrap_or(false),
            };
            updater.wait_for(&app, None);
            if !restart {
                log::info!("the update waits until it is asked for again");
                daemon.go_on().await;
            } else if let Err(e) = updater.install_and_quit(&app, staged).await {
                log::warn!("the update was not started: {e}");
                daemon.go_on().await;
            }
        });
    }

    fn wait_for(&self, app: &AppHandle, decide: Option<oneshot::Sender<bool>>) {
        let status = {
            let mut guard = self.lock();
            guard.status.waiting = decide.is_some();
            guard.decide = decide;
            guard.status.clone()
        };
        let _ = app.emit("update-status", &status);
    }

    async fn install_and_quit(
        &self,
        app: &AppHandle,
        staged: Staged,
    ) -> Result<UpdateStatus, String> {
        let payload = staged.payload.clone();
        let expected = staged.sha256.clone();
        let actual = tokio::task::spawn_blocking(move || file_sha256(&payload))
            .await
            .map_err(|e| format!("update task stopped: {e}"))??;
        if actual != expected {
            self.fail(app, true, plan::checksum_failed_detail());
            return Err(plan::checksum_failed_detail().into());
        }
        let data_dir = crate::daemon::data_dir();
        let stage = stage::dir(&data_dir, std::process::id());
        let installer = spawn_helper(
            staged.kind,
            &staged.version,
            &data_dir.join("updates"),
            &stage,
            &staged.prepared,
            staged.dest.as_deref(),
            app.state::<DaemonHandle>().child_pid(),
            !crate::background::a_window_is_open(app),
        )?;
        stage::note_installer(&stage, installer);
        crate::request_quit(app);
        Ok(self.snapshot())
    }

    pub fn open_installer(&self, app: &AppHandle) -> Result<(), String> {
        let (version, prepared) = self
            .lock()
            .staged
            .as_ref()
            .filter(|s| s.can_open_installer || s.can_apply)
            .map(|s| (s.version.clone(), s.prepared.clone()))
            .ok_or_else(|| "there is no installer to open".to_string())?;
        self.allow_install(app, &version)?;
        app.opener()
            .open_path(prepared.to_string_lossy().to_string(), None::<&str>)
            .map_err(|e| format!("couldn't open the installer: {e}"))
    }

    pub async fn set_automatic(&self, app: &AppHandle, on: bool) -> Result<UpdateStatus, String> {
        let managed = self.refresh_policy();
        if let Err(err) = managed.store_preference(&crate::daemon::data_dir(), on) {
            if managed.toggle_refusal().is_some() {
                self.lock().status.detail = err.clone();
                let _ = app.emit("update-status", &self.snapshot());
            }
            return Err(err);
        }
        {
            let mut guard = self.lock();
            guard.status.automatic = on;
        }
        let status = self.snapshot();
        let _ = app.emit("update-status", &status);
        if on {
            let _ = self.check(app, false).await;
        }
        Ok(self.snapshot())
    }
}

impl From<Arc<Mutex<Inner>>> for Updater {
    fn from(inner: Arc<Mutex<Inner>>) -> Self {
        Self { inner }
    }
}

/// The user's stored choice, unless the machine policy decides.
fn effective_automatic(managed: &Managed) -> bool {
    managed.automatic(load_automatic(&crate::daemon::data_dir()))
}

pub fn install(app: &AppHandle) {
    let current = app
        .config()
        .version
        .clone()
        .unwrap_or_else(|| env!("CARGO_PKG_VERSION").into());
    let status = UpdateStatus {
        phase: "idle".into(),
        current,
        latest: None,
        release_url: None,
        detail: String::new(),
        automatic: effective_automatic(&managed::read()),
        can_apply: false,
        can_open_installer: false,
        announce: false,
        waiting: false,
    };
    app.manage(Updater {
        inner: Arc::new(Mutex::new(Inner {
            busy: false,
            status,
            pending: None,
            staged: None,
            held: None,
            failed: None,
            decide: None,
        })),
    });
}

pub fn start(app: &AppHandle) {
    let data_dir = crate::daemon::data_dir();
    stage::clear_at_launch(
        &data_dir,
        std::process::id(),
        crate::daemon::pid_may_be_alive,
    );
    if let Some(appimage) = std::env::var_os("APPIMAGE") {
        let current = Updater::from_app(app).snapshot().current;
        stage::note_opened(&data_dir, &PathBuf::from(appimage), &current);
    }
    Updater::from_app(app).tell_failure(app, stage::take_failure(&data_dir));
    if cfg!(debug_assertions) {
        return;
    }
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(plan::STARTUP_DELAY).await;
        poll(&app).await;
        loop {
            tokio::time::sleep(plan::CHECK_INTERVAL).await;
            poll(&app).await;
        }
    });
}

async fn poll(app: &AppHandle) {
    stage::sweep(&crate::daemon::data_dir(), crate::daemon::pid_may_be_alive);
    let updater = Updater::from_app(app);
    if !effective_automatic(&updater.refresh_policy()) {
        return;
    }
    let _ = updater.check(app, false).await;
}

pub fn on_menu(app: &AppHandle) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let updater = Updater::from_app(&app);
        let snap = updater.snapshot();
        if snap.phase == "ready" && snap.can_apply {
            let _ = updater.restart(&app).await;
        } else {
            let _ = updater.check(&app, true).await;
        }
    });
}

#[tauri::command]
pub async fn update_status(app: AppHandle) -> UpdateStatus {
    let updater = Updater::from_app(&app);
    updater.refresh_policy();
    updater.snapshot()
}

#[tauri::command]
pub async fn check_for_updates(app: AppHandle) -> Result<UpdateStatus, String> {
    Updater::from_app(&app).check(&app, true).await
}

#[tauri::command]
pub async fn download_update(app: AppHandle) -> Result<UpdateStatus, String> {
    Updater::from_app(&app).download(&app).await
}

#[tauri::command]
pub async fn restart_to_update(app: AppHandle) -> Result<UpdateStatus, String> {
    Updater::from_app(&app).restart(&app).await
}

/// "Later", while the update waits for a step.
#[tauri::command]
pub fn update_later(app: AppHandle) -> UpdateStatus {
    let updater = Updater::from_app(&app);
    updater.decide(false);
    updater.snapshot()
}

#[tauri::command]
pub async fn open_update_installer(app: AppHandle) -> Result<(), String> {
    Updater::from_app(&app).open_installer(&app)
}

#[tauri::command]
pub async fn set_automatic_updates(app: AppHandle, enabled: bool) -> Result<UpdateStatus, String> {
    Updater::from_app(&app).set_automatic(&app, enabled).await
}
