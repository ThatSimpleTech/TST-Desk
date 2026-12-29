//! Started without a window (TD-5603): with the computer, or by an update
//! while no window was open. The page is loaded all the same, out of sight,
//! since the notices come from it. The tray, a second launch or a notice shows
//! the window.

use std::ffi::{OsStr, OsString};

use crate::host::Host;
use crate::quick_entry;

/// No window.
pub(crate) const ARGUMENT: &str = "--background";
/// Beside it: the person chose "Keep working" before an update restarted the
/// app, so the new one quits once the agents are done ([`crate::finishing`]).
pub(crate) const KEEP_WORKING: &str = "--keep-working";

/// Whether *args*, the first of which is the program, ask for no window.
pub(crate) fn asked(args: impl IntoIterator<Item = impl AsRef<OsStr>>) -> bool {
    args.into_iter().skip(1).any(|arg| arg.as_ref() == ARGUMENT)
}

/// Whether *args* ask to go on with "Keep working".
pub(crate) fn keeps_working(args: impl IntoIterator<Item = impl AsRef<OsStr>>) -> bool {
    let mut args = args.into_iter().skip(1);
    args.any(|arg| arg.as_ref() == KEEP_WORKING)
}

/// What the app is started with again after an update: the person finds it as
/// they left it. *a_window*: one is open. *keep_working*: they chose that.
pub(crate) fn arguments(a_window: bool, keep_working: bool) -> Vec<&'static str> {
    match (a_window, keep_working) {
        // The windows are gone, or without a tray minimised.
        (_, true) => vec![ARGUMENT, KEEP_WORKING],
        (false, false) => vec![ARGUMENT],
        (true, false) => Vec::new(),
    }
}

/// *args* for a start that shows a window.
#[cfg_attr(not(unix), allow(dead_code))]
pub(crate) fn without(args: impl Iterator<Item = OsString>) -> impl Iterator<Item = OsString> {
    args.filter(|arg| arg != ARGUMENT && arg != KEEP_WORKING)
}

/// The windows of `tauri.conf.json` open out of sight.
pub(crate) fn hide_windows(config: &mut tauri::Config) {
    for window in &mut config.app.windows {
        window.visible = false;
    }
}

/// What an update starts this app with again.
pub(crate) fn again<H: Host>(host: &H) -> Vec<&'static str> {
    arguments(host.a_window_is_open(), host.finishing().is_wanted())
}

/// *windows*: the label of each, and whether it is visible.
pub(crate) fn one_is_open<'a>(windows: impl IntoIterator<Item = (&'a str, bool)>) -> bool {
    let mut windows = windows.into_iter();
    windows.any(|(label, visible)| label != quick_entry::WINDOW_LABEL && visible)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_one_argument_asks_for_no_window() {
        assert!(asked(["/usr/bin/tst-desk", "--background"]));
        assert!(!asked(["/usr/bin/tst-desk"]));
        assert!(!asked(["--background"]));
        assert!(!asked(["/usr/bin/tst-desk", "--back"]));
    }

    #[test]
    fn a_start_without_a_window_opens_none() {
        let conf = include_str!("../tauri.conf.json");
        let mut config: tauri::Config = serde_json::from_str(conf).unwrap();
        assert!(!config.app.windows.is_empty());
        assert!(config.app.windows.iter().all(|window| window.visible));
        hide_windows(&mut config);
        assert!(config.app.windows.iter().all(|window| !window.visible));
    }

    /// An update opened a window that nobody had open, and forgot that the
    /// app was to quit.
    #[test]
    fn an_update_leaves_the_app_as_the_person_left_it() {
        assert!(one_is_open([("main", false), ("desk-2", true)]));
        assert!(!one_is_open([("main", false)]));
        assert!(!one_is_open([(quick_entry::WINDOW_LABEL, true)]));

        let again = |a_window, keep_working| -> Vec<&str> {
            let program = std::iter::once("/usr/bin/tst-desk");
            program.chain(arguments(a_window, keep_working)).collect()
        };
        for (a_window, keep_working) in [(true, false), (false, false), (true, true), (false, true)]
        {
            let args = again(a_window, keep_working);
            assert_eq!(asked(&args), !a_window || keep_working, "{args:?}");
            assert_eq!(keeps_working(&args), keep_working, "{args:?}");
            let shown = without(args.into_iter().map(OsString::from));
            assert_eq!(shown.collect::<Vec<_>>(), ["/usr/bin/tst-desk"]);
        }
    }
}
