//! Started without a window (TD-5603): with the computer, or by an update
//! while no window was open. The page is loaded all the same, out of sight,
//! since the notices come from it. The tray, a second launch or a notice shows
//! the window.

use tauri::{AppHandle, Manager};

use crate::quick_entry;

/// The app's only argument.
pub(crate) const ARGUMENT: &str = "--background";

/// Whether *args*, the first of which is the program, ask for no window.
pub(crate) fn asked(args: impl IntoIterator<Item = impl AsRef<std::ffi::OsStr>>) -> bool {
    args.into_iter().skip(1).any(|arg| arg.as_ref() == ARGUMENT)
}

/// The windows of `tauri.conf.json` open out of sight.
pub(crate) fn hide_windows(config: &mut tauri::Config) {
    for window in &mut config.app.windows {
        window.visible = false;
    }
}

/// Whether the person has a window in front of them, or in the task bar.
pub(crate) fn a_window_is_open(app: &AppHandle) -> bool {
    app.webview_windows().iter().any(|(label, window)| {
        label != quick_entry::WINDOW_LABEL && window.is_visible().unwrap_or(true)
    })
}

#[cfg(test)]
mod tests {
    use super::asked;

    #[test]
    fn only_the_one_argument_asks_for_no_window() {
        assert!(asked(["/usr/bin/tst-desk", "--background"]));
        assert!(!asked(["/usr/bin/tst-desk"]));
        assert!(!asked(["--background"]));
        assert!(!asked(["/usr/bin/tst-desk", "--back"]));
    }
}
