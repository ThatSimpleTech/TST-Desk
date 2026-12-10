//! System tray (TD-4703): tray tooltip and Quit.
//!
//! Keep the macOS menu bar uncluttered: never render a session-count number
//! beside the tray icon.

use tauri::AppHandle;

pub const TRAY_ID: &str = "tstd-tray";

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
    fn macos_menu_bar_never_shows_session_count() {
        assert_eq!(macos_tray_title(None), None);
        assert_eq!(macos_tray_title(Some(0)), None);
        assert_eq!(macos_tray_title(Some(1)), None);
        assert_eq!(macos_tray_title(Some(42)), None);
        assert_eq!(tray_tooltip_text(), "TST Desk");
    }
}
