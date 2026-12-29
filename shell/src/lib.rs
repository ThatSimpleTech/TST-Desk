mod approval_notice;
mod autostart;
mod background;
mod browser;
pub(crate) mod cu_agent;
pub(crate) mod cu_stop;
#[cfg(target_os = "macos")]
mod cu_ax;
mod cu_capture;
#[cfg(target_os = "macos")]
mod cu_cf;
pub mod cu_identity;
pub mod daemon;
mod edit_menu;
mod finishing;
mod host;
#[cfg(all(test, unix))]
mod host_tests;
mod nav_guard;
mod open_check;
mod quick_entry;
mod quit_question;
mod read_text;
mod received_files;
mod sent_files;
mod session_window;
mod smoke;
#[cfg(target_os = "linux")]
mod sound_env;
mod single_instance;
mod stop_hotkey;
mod tray;
mod updater;
mod webview_menu;
mod webview_watch;

use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};

use daemon::close_hint::{
    take_first_close_hint, CLOSE_HINT_BODY, CLOSE_HINT_EVENT, CLOSE_HINT_TITLE,
};
use daemon::coworker::{
    exit_requested_action, show_target, viewer_window_count, window_close_action_with_count,
    CloseAction, ExitAction, LifecycleEvent, ShowTarget, MAIN_WINDOW_LABEL,
};
#[cfg(not(target_os = "macos"))]
use daemon::coworker::{indicator_badge_count, indicator_window_title};
use daemon::embeddings::EmbeddingsHandle;
use daemon::DaemonHandle;
use read_text::read_text_file;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{Emitter, Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder};
use tauri_plugin_notification::NotificationExt;
use tauri_plugin_window_state::StateFlags;

/// Set at the start of [`request_quit`] so CloseRequested during Quit
/// does not hide, and a second ExitRequested is allowed to finish.
static QUITTING: AtomicBool = AtomicBool::new(false);
static WINDOW_SEQ: AtomicU32 = AtomicU32::new(2);

fn begin_quit() -> bool {
    !QUITTING.swap(true, Ordering::SeqCst)
}

fn is_quitting() -> bool {
    QUITTING.load(Ordering::SeqCst)
}

/// Expose the daemon's live connection info to the frontend (TD-1003 will
/// use the token for an authenticated session link; the port lets the UI
/// build a WS url).
#[tauri::command]
fn get_daemon_info(state: tauri::State<DaemonHandle>) -> Option<serde_json::Value> {
    state.conn_info().map(|c| {
        serde_json::json!({
            "port": c.port,
            "token": c.token,
        })
    })
}

/// Open a local path with the OS default handler (TD-1202: the decisions
/// pane links out to the workspace ledger file). Goes through the opener
/// plugin already registered on the app (TD-4809): its per-platform
/// implementation never routes the path through a shell, so a path is
/// always one argv element. A file that the system would run is shown in
/// an editor or its folder (TD-5583).
#[tauri::command]
fn open_path(app: tauri::AppHandle, path: String) -> Result<(), String> {
    // PKG-12: checked here, at call time; the window has no open-path grant.
    let real = sent_files::for_opener(open_check::openable(&path)?);
    open_check::open(&app, &real).map_err(|e| format!("Could not open {}: {e}", real.display()))
}

/// Palette / menu **Quit TST Desk** (TD-2903). Same path as Cmd+Q.
#[tauri::command]
fn quit_app(app: tauri::AppHandle) {
    quit_question::quit(&app);
}

/// Dock / taskbar badge while a hidden session is still working (TD-2904).
/// Tray tooltip is `set_tray_tooltip` (TD-4703). The UI owns the copy.
/// Tray running-count is TD-4703 (`set_tray_running_count`).
const WINDOW_VISIBILITY_EVENT: &str = "window-visibility";

#[tauri::command]
fn set_coworker_indicator(app: tauri::AppHandle, label: Option<String>) {
    let window = app
        .get_webview_window(MAIN_WINDOW_LABEL)
        .or_else(|| app.webview_windows().into_values().next());
    let Some(window) = window else {
        return;
    };
    #[cfg(target_os = "macos")]
    {
        let _ = window.set_badge_label(label);
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = window.set_badge_count(indicator_badge_count(label.as_deref()));
        let _ = window.set_title(&indicator_window_title(label.as_deref()));
    }
}

/// Settings: end everything (TD-5603).
#[tauri::command]
fn stop_everything(app: tauri::AppHandle) {
    quit_question::stop_everything(&app);
}

fn emit_window_visibility(app: &tauri::AppHandle, visible: bool) {
    let _ = app.emit(WINDOW_VISIBILITY_EVENT, visible);
}

fn raise_window(app: &tauri::AppHandle, window: &WebviewWindow) {
    webview_watch::before_it_is_shown(app);
    let _ = window.unminimize();
    let _ = window.show();
    let _ = window.set_focus();
    // The window is up — the badge must not keep claiming work.
    // The UI also clears; this covers a napping webview.
    #[cfg(target_os = "macos")]
    {
        let _ = window.set_badge_label(None);
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = window.set_badge_count(None);
        let _ = window.set_title(&indicator_window_title(None));
    }
    emit_window_visibility(app, true);
}

/// Tray Show, macOS Reopen and a second launch (TD-5024). With every
/// window closed under Keep running (TD-5020) there is nothing to
/// raise, so this opens a desk window instead of doing nothing.
pub(crate) fn show_any_window(app: &tauri::AppHandle) {
    if webview_watch::window_withheld() {
        return;
    }
    finishing::window_shown(app);
    let windows = app.webview_windows();
    match show_target(windows.keys().map(String::as_str), is_quitting()) {
        ShowTarget::Existing(label) => {
            if let Some(window) = windows.get(&label) {
                raise_window(app, window);
            }
        }
        ShowTarget::OpenNew => {
            if let Err(e) = open_desk_window(app) {
                log::warn!("could not open a desk window: {e}");
            }
        }
        ShowTarget::Nothing => {}
    }
}

#[tauri::command]
fn set_tray_tooltip(app: tauri::AppHandle, tooltip: String) {
    if let Some(tray_icon) = app.tray_by_id(tray::TRAY_ID) {
        let _ = tray_icon.set_tooltip(Some(&tooltip));
    }
}

#[tauri::command]
fn new_desk_window(app: tauri::AppHandle) -> Result<(), String> {
    open_desk_window(&app).map_err(|e| e.to_string())
}

#[tauri::command]
fn approval_notice(
    app: tauri::AppHandle,
    title: String,
    body: String,
    session_id: String,
    tool_call_id: String,
    open_only: bool,
) {
    approval_notice::spawn(app, title, body, session_id, tool_call_id, open_only);
}

fn open_desk_window(app: &tauri::AppHandle) -> tauri::Result<()> {
    if webview_watch::window_withheld() {
        return Ok(());
    }
    finishing::window_shown(app);
    let n = WINDOW_SEQ.fetch_add(1, Ordering::SeqCst);
    let label = format!("desk-{n}");
    WebviewWindowBuilder::new(app, &label, WebviewUrl::App("index.html".into()))
        .title("TST Desk")
        .inner_size(1200.0, 800.0)
        .build()?;
    Ok(())
}

fn build_tray(app: &tauri::App) -> tauri::Result<()> {
    let h = app.handle();
    let show = MenuItem::with_id(h, "tray-show", "Show TST Desk", true, None::<&str>)?;
    let new_win = MenuItem::with_id(h, "tray-new-window", "New window", true, None::<&str>)?;
    let quit = MenuItem::with_id(h, "tray-quit", "Quit TST Desk", true, None::<&str>)?;
    let menu = Menu::with_items(h, &[&show, &new_win, &quit])?;
    app.manage(tray::QuitItem(quit));
    let Some(icon) = app.default_window_icon().cloned() else {
        log::warn!("no default window icon; tray not created");
        return Ok(());
    };
    TrayIconBuilder::with_id(tray::TRAY_ID)
        .icon(icon)
        .menu(&menu)
        .tooltip("TST Desk")
        .on_menu_event(|app, event| match event.id().as_ref() {
            "tray-show" => show_any_window(app),
            "tray-new-window" => {
                let _ = open_desk_window(app);
            }
            // The item then says "Stop everything and quit".
            "tray-quit" if finishing::OF_THE_APP.is_on() => quit_question::stop_and_quit(app),
            "tray-quit" => quit_question::quit(app),
            _ => {}
        })
        .on_tray_icon_event(|tray_icon, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_any_window(tray_icon.app_handle());
            }
        })
        .build(app)?;
    Ok(())
}

/// Quits without a question; a person's Quit is [`quit_question::quit`].
pub(crate) fn request_quit(app: &tauri::AppHandle) {
    if !begin_quit() {
        // A relaunch may be waiting for tstd to stop: Quit then means quit,
        // not relaunch (TD-5427 review round 1).
        webview_watch::cancel_relaunch();
        return;
    }
    log::info!("quit requested; stopping tstd");
    let handle = app.state::<DaemonHandle>().inner().clone();
    let embeddings = app.state::<EmbeddingsHandle>().inner().clone();
    // An engine that is only starting has to answer first (TD-5603), and the
    // supervisor bounds that start itself. The person is not kept waiting.
    let starting = handle.quit_waits_for_a_start();
    if starting {
        for window in app.webview_windows().values() {
            let _ = window.hide();
        }
    }
    handle.request_shutdown();
    embeddings.request_shutdown();
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        // Outer bound if the supervisor never reports done. Its own grace
        // is 5s and resolves when the leader is reaped; Exit must not
        // cut that short.
        if starting {
            handle.wait_for_done().await;
        }
        let _ = tokio::time::timeout(std::time::Duration::from_secs(10), async {
            tokio::join!(handle.wait_for_done(), embeddings.wait_for_done());
        })
        .await;
        end_process(app, webview_watch::exit_code());
    });
}

/// The last step of a quit. Tauri's `exit` ends the process with 0 whatever
/// code it is given (the event loop just exits), so a failing code is applied
/// here, after the same cleanup its `Exit` event would run.
pub(crate) fn end_process(app: tauri::AppHandle, code: i32) {
    if code == 0 {
        app.exit(0);
        return;
    }
    let handle = app.clone();
    let queued = app.run_on_main_thread(move || {
        daemon::on_host_exit(
            &handle.state::<DaemonHandle>(),
            &handle.state::<EmbeddingsHandle>(),
        );
        handle.cleanup_before_exit();
        std::process::exit(code);
    });
    if queued.is_err() {
        std::process::exit(code);
    }
}

/// First hide only: stamp the user-data flag and say close is not quit.
fn maybe_notice_close_is_not_quit(app: &tauri::AppHandle) {
    if !take_first_close_hint(&daemon::data_dir()) {
        return;
    }
    let payload = serde_json::json!({
        "title": CLOSE_HINT_TITLE,
        "body": CLOSE_HINT_BODY,
    });
    let _ = app.emit(CLOSE_HINT_EVENT, payload);
    let _ = app
        .notification()
        .builder()
        .title(CLOSE_HINT_TITLE)
        .body(CLOSE_HINT_BODY)
        .show();
}

fn build_app_menu(app: &tauri::App) -> tauri::Result<Menu<tauri::Wry>> {
    let h = app.handle();
    let quit = MenuItem::with_id(
        h,
        "quit-tst-desk",
        "Quit TST Desk",
        true,
        Some("CmdOrCtrl+Q"),
    )?;
    let check_updates = MenuItem::with_id(
        h,
        "check-for-updates",
        "Check for Updates…",
        true,
        None::<&str>,
    )?;
    app.manage(updater::UpdateMenu(check_updates.clone()));
    // Linux drops the predefined Undo and Redo; ours stand in (TD-5407).
    #[cfg(target_os = "linux")]
    let (undo, redo) = (
        MenuItem::with_id(h, edit_menu::UNDO_ID, "Undo", true, Some("CmdOrCtrl+Z"))?,
        MenuItem::with_id(h, edit_menu::REDO_ID, "Redo", true, Some("CmdOrCtrl+Shift+Z"))?,
    );
    #[cfg(not(target_os = "linux"))]
    let (undo, redo) = (
        PredefinedMenuItem::undo(h, None)?,
        PredefinedMenuItem::redo(h, None)?,
    );
    let edit = Submenu::with_items(
        h,
        "Edit",
        true,
        &[
            &undo,
            &redo,
            &PredefinedMenuItem::separator(h)?,
            &PredefinedMenuItem::cut(h, None)?,
            &PredefinedMenuItem::copy(h, None)?,
            &PredefinedMenuItem::paste(h, None)?,
            &PredefinedMenuItem::select_all(h, None)?,
        ],
    )?;

    #[cfg(target_os = "macos")]
    {
        let app_menu = Submenu::with_items(
            h,
            "TST Desk",
            true,
            &[
                &PredefinedMenuItem::about(h, None, None)?,
                &PredefinedMenuItem::separator(h)?,
                &check_updates,
                &PredefinedMenuItem::separator(h)?,
                &PredefinedMenuItem::hide(h, None)?,
                &PredefinedMenuItem::hide_others(h, None)?,
                &PredefinedMenuItem::separator(h)?,
                &quit,
            ],
        )?;
        let window = Submenu::with_items(
            h,
            "Window",
            true,
            &[
                &PredefinedMenuItem::minimize(h, None)?,
                &PredefinedMenuItem::close_window(h, None)?,
            ],
        )?;
        Menu::with_items(h, &[&app_menu, &edit, &window])
    }

    #[cfg(not(target_os = "macos"))]
    {
        let file = Submenu::with_items(h, "File", true, &[&check_updates, &quit])?;
        Menu::with_items(h, &[&file, &edit])
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    // TD-5427: before any thread and any web view exists.
    webview_watch::before_start();
    #[cfg(target_os = "linux")]
    sound_env::before_start();
    let background = background::asked(std::env::args_os());
    let keep_working = background::keeps_working(std::env::args_os());
    let mut context = tauri::generate_context!();
    let mut kept = StateFlags::all();
    if background {
        background::hide_windows(context.config_mut());
        // It would show a window that was open when the app last quit.
        kept.remove(StateFlags::VISIBLE);
    }
    tauri::Builder::default()
        // TD-5024: first, so a second launch hands over and exits before
        // any other plugin, window or daemon supervisor starts in it.
        .plugin(single_instance::plugin())
        // RENDERSEC-01: no webview navigates away from the app.
        .plugin(nav_guard::plugin())
        .plugin(webview_menu::plugin())
        // TD-5427: a web view that cannot draw is never left blank.
        .plugin(webview_watch::plugin())
        .plugin(
            tauri_plugin_window_state::Builder::default()
                .with_state_flags(kept)
                .with_denylist(&[quick_entry::WINDOW_LABEL])
                .skip_initial_state(quick_entry::WINDOW_LABEL)
                .build(),
        )
        .plugin(tauri_plugin_dialog::init())
        // TD-1201: the stack panel opens resolved steering files in the
        // system editor. Paths come from the daemon's assembled stack.
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_notification::init())
        .setup(move |app| {
            updater::install(app.handle());
            // A setup error panics the app. A log folder that cannot be
            // opened must not keep TST Desk from starting (TD-5021).
            if let Err(e) = app
                .handle()
                .plugin(daemon::log_files::host_log_plugin(&daemon::data_dir()))
            {
                eprintln!("host log not started: {e}");
            }
            log::info!(
                "host started (pid {}, version {}{})",
                std::process::id(),
                app.package_info().version,
                if background { ", without a window" } else { "" }
            );
            if background {
                finishing::show_dock_icon(app.handle(), false);
            }
            app.set_menu(build_app_menu(app)?)?;
            if let Err(e) = build_tray(app) {
                log::warn!("tray icon not created: {e}");
            }
            // Spawn and supervise the daemon for the life of the app.
            // Embeddings is a parallel supervisor (TD-2204): its death
            // never shares tstd's restart budget.
            let data_dir = daemon::data_dir();
            // Bind the CU socket first so tstd does not take over actuation.
            cu_agent::bind_and_serve(&data_dir);
            // TD-5471: before the daemon starts, so its first turn can offer the browser.
            browser::start(app.handle(), &data_dir);
            let handle = daemon::start(app.handle().clone(), data_dir.clone());
            let embeddings = daemon::embeddings::start(data_dir);
            app.manage(handle);
            app.manage(embeddings);
            // One global-shortcut plugin; each shortcut registers its own
            // handler (quick entry on macOS, the stop shortcut everywhere).
            app.handle()
                .plugin(tauri_plugin_global_shortcut::Builder::new().build())?;
            stop_hotkey::setup(app.handle(), &daemon::data_dir());
            quick_entry::setup(app)?;
            updater::start(app.handle());
            webview_watch::start(app.handle(), background);
            // WEBKIT-03: only with TST_DESK_SMOKE_REPORT set (package.yml).
            smoke::start(app.handle());
            tauri::async_runtime::spawn_blocking(autostart::refresh);
            if keep_working {
                finishing::begin(app.handle());
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_daemon_info,
            daemon::again::daemon_status,
            daemon::again::start_engine_again,
            open_path,
            read_text_file,
            sent_files::sent_file_status,
            sent_files::sent_file_open,
            sent_files::sent_file_reveal,
            sent_files::sent_file_save_as,
            received_files::received_file_begin,
            received_files::received_file_append,
            received_files::received_file_finish,
            received_files::received_file_discard,
            quit_app,
            stop_everything,
            autostart::autostart_state,
            autostart::set_autostart,
            set_coworker_indicator,
            set_tray_tooltip,
            new_desk_window,
            approval_notice,
            quick_entry::get_last_workspace,
            quick_entry::set_last_workspace,
            quick_entry::hide_quick_entry,
            tray::set_tray_running_count,
            session_window::open_session_window,
            smoke::smoke_report,
            webview_watch::ui_painted,
            updater::check_for_updates,
            updater::update_status,
            updater::download_update,
            updater::restart_to_update,
            updater::update_later,
            updater::open_update_installer,
            updater::set_automatic_updates,
            browser::browser_place,
            browser::browser_park,
            browser::browser_open,
            browser::browser_go,
            browser::browser_stop,
            browser::browser_tabs,
        ])
        .on_menu_event(|app, event| match event.id().as_ref() {
            "quit-tst-desk" => quit_question::quit(app),
            "check-for-updates" => updater::on_menu(app),
            id => {
                if let Some(command) = edit_menu::command_for(id) {
                    // Every window gets it; only the focused one has a field to act on.
                    let _ = app.emit(edit_menu::EVENT, command);
                }
            }
        })
        .on_window_event(|window, event| {
            if matches!(event, tauri::WindowEvent::Focused(true))
                && window.label() != quick_entry::WINDOW_LABEL
                && window.is_visible().unwrap_or(false)
            {
                finishing::window_focused(window.app_handle());
            }
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if is_quitting() {
                    return;
                }
                if window.label() == quick_entry::WINDOW_LABEL {
                    api.prevent_close();
                    let _ = window.hide();
                    return;
                }
                if session_window::is_session_window_label(window.label()) {
                    return;
                }
                let coworker_on = daemon::load_coworker(&daemon::data_dir());
                let windows = window.app_handle().webview_windows();
                let count = viewer_window_count(windows.keys().map(String::as_str));
                match window_close_action_with_count(
                    LifecycleEvent::CloseRequested,
                    coworker_on,
                    count,
                ) {
                    CloseAction::Destroy => {}
                    CloseAction::Hide => {
                        api.prevent_close();
                        // Close ≠ quit. The host stays up so reopen does
                        // not spawn a second process; tstd keeps running.
                        let _ = window.hide();
                        emit_window_visibility(window.app_handle(), false);
                        maybe_notice_close_is_not_quit(window.app_handle());
                    }
                    CloseAction::Shutdown => {
                        api.prevent_close();
                        quit_question::quit(window.app_handle());
                    }
                }
            }
        })
        .build(context)
        .expect("error while building tauri application")
        .run(move |app_handle, event| {
            match event {
                // The last window was destroyed (code None), or our own
                // app.exit. Dock, AppleScript, and logout do not raise
                // this on macOS; they arrive as Exit.
                tauri::RunEvent::ExitRequested { code, api, .. } => {
                    let coworker_on = daemon::load_coworker(&daemon::data_dir());
                    let tray_ok = app_handle.tray_by_id(tray::TRAY_ID).is_some();
                    match exit_requested_action(code, is_quitting(), coworker_on, tray_ok) {
                        ExitAction::Exit => {}
                        ExitAction::StayInTray => {
                            api.prevent_exit();
                            log::info!("last window closed; staying in the tray");
                            maybe_notice_close_is_not_quit(app_handle);
                        }
                        ExitAction::Shutdown => {
                            api.prevent_exit();
                            quit_question::quit(app_handle);
                        }
                    }
                }
                tauri::RunEvent::Exit => {
                    // In-app quit has already asked the supervisor to stop.
                    // Dock, AppleScript, logout, and restart are Exit with
                    // no ExitRequested (tao has no applicationShouldTerminate).
                    // That path shuts down on this thread. See daemon::system_exit.
                    daemon::on_host_exit(
                        &app_handle.state::<DaemonHandle>(),
                        &app_handle.state::<EmbeddingsHandle>(),
                    );
                }
                #[cfg(target_os = "macos")]
                tauri::RunEvent::Reopen { .. } => show_any_window(app_handle),
                _ => {}
            }
        });
}
