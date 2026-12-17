//! The browser on macOS: one `WKWebView` per chat, made and kept by the host.
//!
//! Everything here runs on the main thread. Tabs live in a thread-local map;
//! requests from the socket's threads come over with [`on_main`]. Where a
//! tab sits is `place.rs`; the daemon's requests are `requests.rs`.

mod delegate;
mod downloads;
mod logins;
mod native;
mod place;
mod requests;

pub use place::place;
use place::{ensure_on_screen, hold, park};
pub use requests::handle;

use std::cell::RefCell;
use std::collections::HashMap;
use std::sync::mpsc::{channel, Receiver, Sender};
use std::time::Duration;

use objc2::rc::Retained;
use objc2::runtime::ProtocolObject;
use objc2::{available, msg_send, sel, MainThreadMarker, MainThreadOnly};
use objc2_app_kit::NSWindow;
use objc2_foundation::{
    NSObjectProtocol, NSPoint, NSRect, NSSize, NSString, NSURLRequest, NSURL, NSUUID,
};
use objc2_web_kit::{WKWebView, WKWebViewConfiguration, WKWebsiteDataStore};

use super::wire::{GoAction, Refusal};
use super::{TabEvent, TabInfo};

/// A tab no pane shows is laid out at a desktop size.
const PARKED: (f64, f64) = (1280.0, 800.0);
/// The browser's own saved profile: its logins, apart from the app's window.
const PROFILE_ID: [u8; 16] = *b"TST-Desk-browser";
/// Safari's agent: some sign-in pages refuse an embedded browser's default.
const USER_AGENT: &str = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) \
    AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15";
/// How long a page script, screenshot, click or key may take.
const ANSWER: Duration = Duration::from_secs(30);

struct Tab {
    view: Retained<WKWebView>,
    // The view holds its delegates weakly.
    _delegate: Retained<delegate::TabDelegate>,
    shown_in: Option<String>,
    downloads: Vec<String>,
    /// The person pressed Stop in the pane; cleared by Resume.
    stopped: bool,
}

/// What a `file:` page may read.
enum ReadAccess {
    /// Its own folder: the model's default.
    OwnFolder,
    /// A folder the daemon names (the workspace, or the file's folder).
    Folder(String),
    /// Anything: the person's own address bar.
    Everything,
}

type LoadResult = Result<(), String>;

thread_local! {
    static TABS: RefCell<HashMap<String, Tab>> = RefCell::new(HashMap::new());
    static WAITERS: RefCell<HashMap<String, Vec<Sender<LoadResult>>>> =
        RefCell::new(HashMap::new());
    static HOLD: RefCell<Option<Retained<NSWindow>>> = const { RefCell::new(None) };
}

/// Run *f* on the main thread and wait for its answer.
fn on_main<T, F>(f: F) -> Result<T, Refusal>
where
    T: Send + 'static,
    F: FnOnce(MainThreadMarker) -> T + Send + 'static,
{
    if let Some(mtm) = MainThreadMarker::new() {
        return Ok(f(mtm));
    }
    let app = super::app().ok_or_else(|| Refusal::new("failed", "The app is still starting."))?;
    let (tx, rx) = channel();
    app.run_on_main_thread(move || {
        if let Some(mtm) = MainThreadMarker::new() {
            let _ = tx.send(f(mtm));
        }
    })
    .map_err(|e| Refusal::new("failed", e.to_string()))?;
    rx.recv_timeout(ANSWER)
        .map_err(|_| Refusal::new("timeout", "The app did not answer in time."))
}

fn wait<T>(rx: Receiver<T>) -> Result<T, Refusal> {
    rx.recv_timeout(ANSWER)
        .map_err(|_| Refusal::new("timeout", "The page did not answer in time."))
}

// ---- the pane's commands ----

pub fn park_cmd(tab: String) -> Result<(), String> {
    on_main(move |mtm| park(mtm, &tab)).map_err(|r| r.message)
}

pub fn open_cmd(tab: String, url: String) -> Result<(), String> {
    on_main(move |mtm| {
        let view = ensure_tab(mtm, &tab, "person");
        load(&view, &url, ReadAccess::Everything);
    })
    .map_err(|r| r.message)
}

pub fn go_cmd(tab: String, action: GoAction) -> Result<(), String> {
    on_main(move |_| requests::go(&tab, action).map(drop))
        .and_then(|r| r)
        .map_err(|r| r.message)
}

/// The pane's Stop and Resume. Stop also halts what the page is loading.
pub fn stop_cmd(tab: String, stopped: bool) -> Result<(), String> {
    on_main(move |_| {
        let view = view_of(&tab).map_err(|_| "no_tab".to_string())?;
        TABS.with(|t| {
            if let Some(entry) = t.borrow_mut().get_mut(&tab) {
                entry.stopped = stopped;
            }
        });
        if stopped {
            unsafe { view.stopLoading() };
            wake(&tab, Err("The person stopped the browser.".into()));
        }
        emit_tab(&tab, false, None);
        Ok(())
    })
    .map_err(|r| r.message)?
}

/// Whether the person has stopped *tab*.
fn is_stopped(tab: &str) -> bool {
    TABS.with(|t| t.borrow().get(tab).is_some_and(|e| e.stopped))
}

pub fn tabs_cmd() -> Vec<TabInfo> {
    on_main(|_| tab_ids().iter().filter_map(|t| info(t)).collect()).unwrap_or_default()
}

// ---- tabs ----

fn tab_ids() -> Vec<String> {
    TABS.with(|t| t.borrow().keys().cloned().collect())
}

fn view_of(tab: &str) -> Result<Retained<WKWebView>, Refusal> {
    TABS.with(|t| t.borrow().get(tab).map(|t| t.view.clone()))
        .ok_or_else(|| Refusal::new("no_tab", "This chat has no page open. Open one first."))
}

/// The tab's view, on screen so it draws and takes input.
fn ready_view(mtm: MainThreadMarker, tab: &str) -> Result<Retained<WKWebView>, Refusal> {
    let view = view_of(tab)?;
    ensure_on_screen(mtm, tab, &view);
    Ok(view)
}

fn ensure_tab(mtm: MainThreadMarker, tab: &str, opener: &'static str) -> Retained<WKWebView> {
    if let Ok(view) = view_of(tab) {
        return view;
    }
    let delegate = delegate::TabDelegate::new(mtm, tab);
    let config = unsafe { WKWebViewConfiguration::new(mtm) };
    unsafe { config.setWebsiteDataStore(&profile(mtm)) };
    logins::watch_passwords(mtm, &config, &delegate);
    let frame = NSRect::new(NSPoint::new(0.0, 0.0), NSSize::new(PARKED.0, PARKED.1));
    let view =
        unsafe { WKWebView::initWithFrame_configuration(WKWebView::alloc(mtm), frame, &config) };
    unsafe { view.setCustomUserAgent(Some(&NSString::from_str(USER_AGENT))) };
    keep_drawing_when_covered(&view);
    unsafe {
        view.setNavigationDelegate(Some(ProtocolObject::from_ref(&*delegate)));
        view.setUIDelegate(Some(ProtocolObject::from_ref(&*delegate)));
    }
    TABS.with(|t| {
        t.borrow_mut().insert(
            tab.to_string(),
            Tab {
                view: view.clone(),
                _delegate: delegate,
                shown_in: None,
                downloads: Vec::new(),
                stopped: false,
            },
        )
    });
    hold(mtm, &view);
    emit_tab(tab, false, Some(opener));
    view
}

fn profile(mtm: MainThreadMarker) -> Retained<WKWebsiteDataStore> {
    if available!(macos = 14.0) {
        let id = NSUUID::from_bytes(PROFILE_ID);
        unsafe { WKWebsiteDataStore::dataStoreForIdentifier(&id, mtm) }
    } else {
        unsafe { WKWebsiteDataStore::defaultDataStore(mtm) }
    }
}

/// WebKit stops drawing a page whose window other windows cover. Its switch
/// for that is unlisted, so it is used only when the view answers to it.
fn keep_drawing_when_covered(view: &WKWebView) {
    let switch = sel!(_setWindowOcclusionDetectionEnabled:);
    if view.respondsToSelector(switch) {
        let _: () = unsafe { msg_send![view, _setWindowOcclusionDetectionEnabled: false] };
    }
}

fn load(view: &WKWebView, url: &str, access: ReadAccess) {
    let Some(url) = NSURL::URLWithString(&NSString::from_str(url)) else {
        return;
    };
    if url.isFileURL() {
        // The daemon applies the file tools' folder rules before it opens a
        // file, and names the folder the page may read (TD-5471). WebKit
        // holds the page to it, links included.
        let folder = match access {
            ReadAccess::Everything => NSURL::fileURLWithPath(&NSString::from_str("/")),
            ReadAccess::Folder(path) => NSURL::fileURLWithPath(&NSString::from_str(&path)),
            ReadAccess::OwnFolder => match url.URLByDeletingLastPathComponent() {
                Some(own) => own,
                None => return,
            },
        };
        let _ = unsafe { view.loadFileURL_allowingReadAccessToURL(&url, &folder) };
        return;
    }
    let request = NSURLRequest::requestWithURL(&url);
    let _ = unsafe { view.loadRequest(&request) };
}

fn close(tab: &str) {
    let Some(gone) = TABS.with(|t| t.borrow_mut().remove(tab)) else {
        return;
    };
    unsafe {
        gone.view.stopLoading();
        gone.view.setNavigationDelegate(None);
        gone.view.setUIDelegate(None);
        gone.view
            .configuration()
            .userContentController()
            .removeAllScriptMessageHandlers();
    }
    gone.view.removeFromSuperview();
    wake(tab, Err("The tab was closed.".into()));
    super::emit(TabEvent {
        info: TabInfo {
            tab: tab.to_string(),
            url: String::new(),
            title: String::new(),
            loading: false,
            window: None,
            downloads: Vec::new(),
            stopped: false,
        },
        closed: true,
        opened_by: None,
    });
}

fn set_shown(tab: &str, window: Option<String>) {
    TABS.with(|t| {
        if let Some(entry) = t.borrow_mut().get_mut(tab) {
            entry.shown_in = window;
        }
    });
}

fn info(tab: &str) -> Option<TabInfo> {
    let (view, window, downloads, stopped) = TABS.with(|t| {
        t.borrow().get(tab).map(|e| {
            (
                e.view.clone(),
                e.shown_in.clone(),
                e.downloads.clone(),
                e.stopped,
            )
        })
    })?;
    let url = unsafe { view.URL() }
        .and_then(|u| u.absoluteString())
        .map(|s| s.to_string())
        .unwrap_or_default();
    let title = unsafe { view.title() }
        .map(|s| s.to_string())
        .unwrap_or_default();
    Some(TabInfo {
        tab: tab.to_string(),
        url,
        title,
        loading: unsafe { view.isLoading() },
        window,
        downloads,
        stopped,
    })
}

fn emit_tab(tab: &str, closed: bool, opened_by: Option<&'static str>) {
    if let Some(info) = info(tab) {
        super::emit(TabEvent {
            info,
            closed,
            opened_by,
        });
    }
}

// ---- loads ----

fn add_waiter(tab: &str) -> Receiver<LoadResult> {
    let (tx, rx) = channel();
    WAITERS.with(|w| w.borrow_mut().entry(tab.to_string()).or_default().push(tx));
    rx
}

fn wake(tab: &str, result: LoadResult) {
    let waiting = WAITERS
        .with(|w| w.borrow_mut().remove(tab))
        .unwrap_or_default();
    for tx in waiting {
        let _ = tx.send(result.clone());
    }
}

/// A delegate's word that a load ended, well or not.
pub(crate) fn load_ended(tab: &str, result: LoadResult) {
    wake(tab, result);
    emit_tab(tab, false, None);
}

/// A delegate's word that the page's address or state changed.
pub(crate) fn changed(tab: &str) {
    emit_tab(tab, false, None);
}
