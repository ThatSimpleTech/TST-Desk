//! A second launch shows the running app (TD-5024).
//!
//! Without this a relaunch was a second host with its own tray, attached
//! to the same tstd while tstd's `--parent-pid` still named the first
//! host. tauri-plugin-single-instance hands the launch to the running
//! process (D-Bus on Linux, a local socket on macOS, a named mutex and
//! window message on Windows); the second process exits in the plugin's
//! setup, before it spawns or attaches to anything.

use tauri::plugin::TauriPlugin;
use tauri::Wry;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum SecondInstanceAction {
    Show,
    /// The start with the computer, and the app was open already (TD-5603).
    Nothing,
}

/// Only `--background` is looked for. The second launch's argv and cwd are
/// never logged.
pub(crate) fn on_second_instance(argv: &[String]) -> SecondInstanceAction {
    if crate::background::asked(argv) {
        SecondInstanceAction::Nothing
    } else {
        SecondInstanceAction::Show
    }
}

pub(crate) fn plugin() -> TauriPlugin<Wry> {
    tauri_plugin_single_instance::init(|app, argv, _cwd| match on_second_instance(&argv) {
        SecondInstanceAction::Show => {
            log::info!("second launch; showing the running app");
            crate::show_any_window(app);
        }
        SecondInstanceAction::Nothing => {
            log::info!("second launch without a window; the app is running");
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn second_launch_shows_the_running_app() {
        let launched = |args: &[&str]| {
            let argv: Vec<String> = args.iter().map(|arg| arg.to_string()).collect();
            on_second_instance(&argv)
        };
        assert_eq!(launched(&["tst-desk"]), SecondInstanceAction::Show);
        assert_eq!(
            launched(&["tst-desk", "--background"]),
            SecondInstanceAction::Nothing
        );
    }
}
