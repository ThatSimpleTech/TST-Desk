//! System tray (TD-4703): tray tooltip and Quit.
//!
//! Keep the macOS menu bar uncluttered: never render a session-count number
//! beside the tray icon.

use tauri::menu::MenuItem;
use tauri::{AppHandle, Manager, Wry};

pub const TRAY_ID: &str = "tstd-tray";

/// The menu's last item. It says what is going on while the app only waits
/// for its agents (TD-5603).
pub struct QuitItem(pub MenuItem<Wry>);

fn quit_label(finishing: Option<usize>) -> String {
    match finishing {
        None => "Quit TST Desk".into(),
        Some(1) => "Working: 1 chat. Stop everything and quit".into(),
        Some(n) => format!("Working: {n} chats. Stop everything and quit"),
    }
}

/// *finishing*: how many chats are at work, once the windows were closed for
/// "Keep working".
pub(crate) fn set_quit_label(app: &AppHandle, finishing: Option<usize>) {
    if let Some(item) = app.try_state::<QuitItem>() {
        let _ = item.0.set_text(quit_label(finishing));
    }
}

/// Whether there is an icon that a person can see and click.
pub(crate) fn is_shown(app: &AppHandle) -> bool {
    app.tray_by_id(TRAY_ID).is_some() && has_a_place()
}

/// GNOME shows no tray icons without an extension, and says nothing to an app
/// that has one. The desktop tells whether anything shows them.
#[cfg(target_os = "linux")]
fn has_a_place() -> bool {
    use webkit2gtk::gio;
    use webkit2gtk::glib::prelude::ToVariant;
    const WATCHER: &str = "org.kde.StatusNotifierWatcher";
    let Ok(bus) = gio::bus_get_sync(gio::BusType::Session, gio::Cancellable::NONE) else {
        return false;
    };
    let answer = bus.call_sync(
        Some(WATCHER),
        "/StatusNotifierWatcher",
        "org.freedesktop.DBus.Properties",
        "Get",
        Some(&(WATCHER, "IsStatusNotifierHostRegistered").to_variant()),
        None,
        gio::DBusCallFlags::NO_AUTO_START,
        1000,
        gio::Cancellable::NONE,
    );
    answer
        .ok()
        .and_then(|answer| answer.child_value(0).as_variant())
        .and_then(|value| value.get::<bool>())
        .unwrap_or(false)
}

#[cfg(not(target_os = "linux"))]
fn has_a_place() -> bool {
    true
}

/// Tooltip text for the tray icon. Never puts a session count in the menu bar.
pub fn tray_tooltip_text() -> &'static str {
    "TST Desk"
}

/// macOS menu bar title beside the icon — always None so no session count shows.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub fn macos_tray_title(_count: Option<u32>) -> Option<String> {
    None
}

#[tauri::command]
pub fn set_tray_running_count(app: AppHandle, count: Option<u32>) {
    let Some(tray) = app.tray_by_id(TRAY_ID) else {
        return;
    };
    let _ = tray.set_tooltip(Some(tray_tooltip_text()));
    #[cfg(target_os = "macos")]
    {
        let _ = tray.set_title(macos_tray_title(count));
    }
    #[cfg(not(target_os = "macos"))]
    let _ = count;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_menu_says_what_quit_ends() {
        assert_eq!(quit_label(None), "Quit TST Desk");
        assert_eq!(
            quit_label(Some(2)),
            "Working: 2 chats. Stop everything and quit"
        );
        assert_eq!(
            quit_label(Some(1)),
            "Working: 1 chat. Stop everything and quit"
        );
    }

    #[test]
    fn macos_menu_bar_never_shows_session_count() {
        assert_eq!(macos_tray_title(None), None);
        assert_eq!(macos_tray_title(Some(0)), None);
        assert_eq!(macos_tray_title(Some(1)), None);
        assert_eq!(macos_tray_title(Some(42)), None);
        assert_eq!(tray_tooltip_text(), "TST Desk");
    }
}
