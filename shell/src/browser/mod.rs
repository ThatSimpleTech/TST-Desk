//! TST Desk's own browser (TD-5471).
//!
//! Each chat gets a tab: a page view the host makes itself, outside Tauri's
//! webviews, so a page has no way into the app's commands, and the app's
//! windows stay single-webview windows for the code that looks them up.
//! The window's Browser pane places a chat's tab over the pane; a tab no pane
//! shows waits, still drawing, in an invisible window. The daemon drives tabs
//! over `browser.sock`; the pane drives them with the commands below.
//!
//! macOS only for now (TD-5474): elsewhere the socket is not served, so the
//! daemon does not offer the browser tools, and the commands say so.

// The browser runs on macOS only so far (TD-5474): elsewhere its parts
// compile, for their tests, but nothing calls them.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
mod keys;
#[cfg(target_os = "macos")]
mod mac;
#[cfg(unix)]
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
mod server;
#[cfg_attr(not(target_os = "macos"), allow(dead_code, unused_imports))]
pub mod wire;

use std::path::Path;
use std::sync::OnceLock;

use serde::Serialize;
use tauri::{AppHandle, Emitter};

/// The event the Browser panes listen to.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub const EVENT: &str = "browser-tab";

static APP: OnceLock<AppHandle> = OnceLock::new();
static DATA_DIR: OnceLock<std::path::PathBuf> = OnceLock::new();

/// What the panes know about a tab.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct TabInfo {
    pub tab: String,
    pub url: String,
    pub title: String,
    pub loading: bool,
    /// The window the tab is shown in, or `None` when it waits out of sight.
    pub window: Option<String>,
    /// Files the tab downloaded, newest last.
    pub downloads: Vec<String>,
    /// The person pressed Stop: the daemon's requests are refused until Resume.
    pub stopped: bool,
}

/// A change to one tab, sent to every window.
#[derive(Debug, Clone, Serialize)]
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub struct TabEvent {
    #[serde(flatten)]
    pub info: TabInfo,
    pub closed: bool,
    /// Set on the event for a tab's creation only: "model" or "person".
    pub opened_by: Option<&'static str>,
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub(crate) fn emit(event: TabEvent) {
    if let Some(app) = APP.get() {
        let _ = app.emit(EVENT, event);
    }
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub(crate) fn app() -> Option<&'static AppHandle> {
    APP.get()
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub(crate) fn data_dir() -> Option<&'static Path> {
    DATA_DIR.get().map(|p| p.as_path())
}

/// Serve `{data_dir}/browser.sock`. Failure is logged, not fatal: the daemon
/// then simply does not offer the browser.
pub fn start(app: &AppHandle, data_dir: &Path) {
    let _ = APP.set(app.clone());
    let _ = DATA_DIR.set(data_dir.to_path_buf());
    #[cfg(target_os = "macos")]
    match server::bind(data_dir) {
        Ok(listener) => {
            let _ = std::thread::Builder::new()
                .name("browser".into())
                .spawn(move || server::serve(listener, mac::handle));
        }
        Err(e) => log::warn!("browser socket not bound: {e}"),
    }
    #[cfg(not(target_os = "macos"))]
    let _ = data_dir;
}

#[cfg(not(target_os = "macos"))]
const UNSUPPORTED: &str = "TST Desk's browser is not on this system yet.";

/// Show *tab* over the pane's body: CSS px of the calling window's page.
#[tauri::command]
pub fn browser_place(
    window: tauri::Window,
    tab: String,
    x: f64,
    y: f64,
    width: f64,
    height: f64,
) -> Result<(), String> {
    wire::check_tab(&tab).map_err(|r| r.message)?;
    if ![x, y, width, height].iter().all(|v| v.is_finite()) || width < 1.0 || height < 1.0 {
        return Err("The pane has no room for the page.".into());
    }
    #[cfg(target_os = "macos")]
    return mac::place(&window, tab, (x, y, width, height));
    #[cfg(not(target_os = "macos"))]
    {
        let _ = window;
        Err(UNSUPPORTED.into())
    }
}

/// Move *tab* out of sight; it keeps running.
#[tauri::command]
pub fn browser_park(tab: String) -> Result<(), String> {
    wire::check_tab(&tab).map_err(|r| r.message)?;
    #[cfg(target_os = "macos")]
    return mac::park_cmd(tab);
    #[cfg(not(target_os = "macos"))]
    Err(UNSUPPORTED.into())
}

/// The address bar: open *url* in *tab*, making the tab if needed.
#[tauri::command]
pub fn browser_open(tab: String, url: String) -> Result<(), String> {
    wire::check_tab(&tab).map_err(|r| r.message)?;
    let url = wire::parse_url(&url).map_err(|r| r.code.to_string())?;
    #[cfg(target_os = "macos")]
    return mac::open_cmd(tab, url.to_string());
    #[cfg(not(target_os = "macos"))]
    {
        let _ = url;
        Err(UNSUPPORTED.into())
    }
}

/// Back, forward or reload, from the pane's toolbar.
#[tauri::command]
pub fn browser_go(tab: String, action: wire::GoAction) -> Result<(), String> {
    wire::check_tab(&tab).map_err(|r| r.message)?;
    #[cfg(target_os = "macos")]
    return mac::go_cmd(tab, action);
    #[cfg(not(target_os = "macos"))]
    {
        let _ = action;
        Err(UNSUPPORTED.into())
    }
}

/// The pane's Stop (true) and Resume (false) for *tab*.
#[tauri::command]
pub fn browser_stop(tab: String, stopped: bool) -> Result<(), String> {
    wire::check_tab(&tab).map_err(|r| r.message)?;
    #[cfg(target_os = "macos")]
    return mac::stop_cmd(tab, stopped);
    #[cfg(not(target_os = "macos"))]
    {
        let _ = stopped;
        Err(UNSUPPORTED.into())
    }
}

/// Every open tab, for a pane that just mounted.
#[tauri::command]
pub fn browser_tabs() -> Vec<TabInfo> {
    #[cfg(target_os = "macos")]
    return mac::tabs_cmd();
    #[cfg(not(target_os = "macos"))]
    Vec::new()
}
