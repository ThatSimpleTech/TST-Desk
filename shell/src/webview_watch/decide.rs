//! What to do about a start whose web view does not draw (TD-5427). No
//! Tauri and no clock here, so every outcome is tested directly.

use std::time::Duration;

/// WebKitGTK reads this once per process, before it starts a web process.
pub const COMPOSITING_VAR: &str = "WEBKIT_DISABLE_COMPOSITING_MODE";
/// The variable behind the failure seen in the field: a graphics override
/// that leaves WebKitGTK no EGL display.
pub const EGL_VENDOR_VAR: &str = "__EGL_VENDOR_LIBRARY_FILENAMES";

/// How this process was started.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Start {
    /// Why the previous process relaunched into this one, if it did.
    pub relaunched: Option<String>,
    /// [`COMPOSITING_VAR`] as this process found it, whoever set it.
    pub compositing_var: Option<String>,
}

/// What kept the main window from drawing.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Failure {
    /// The web process ended; the text says how.
    #[cfg_attr(not(target_os = "linux"), allow(dead_code))] // only Linux watches
    ProcessDied(&'static str),
    /// No ready signal arrived in this long.
    NoPaint(Duration),
}

impl Failure {
    pub fn reason(self) -> String {
        match self {
            Self::ProcessDied(how) => format!("the web process {how}"),
            Self::NoPaint(waited) => format!("no ready signal within {} s", waited.as_secs()),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Action {
    /// Start the app again with compositing disabled.
    Relaunch { reason: String },
    /// Say so in a native dialog and exit with an error.
    GiveUp { reason: String },
}

/// The main window as it stands when the wait runs out.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Window {
    Shown,
    /// Hidden or minimised: WebKit draws no frames then, so silence says nothing.
    Hidden,
    Closed,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Tick {
    Act(Action),
    WaitAgain,
    Stop,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Phase {
    Waiting,
    Painted,
    Acted,
}

/// One start's watch. It acts at most once.
#[derive(Debug)]
pub struct Watch {
    start: Start,
    phase: Phase,
}

impl Watch {
    pub fn new(start: Start) -> Self {
        Self {
            start,
            phase: Phase::Waiting,
        }
    }

    pub fn start(&self) -> &Start {
        &self.start
    }

    /// The ready signal. True the first time, while the watch is still waiting.
    pub fn painted(&mut self) -> bool {
        let first = self.phase == Phase::Waiting;
        if first {
            self.phase = Phase::Painted;
        }
        first
    }

    /// A failed start. `None` once the window has painted or an action is
    /// under way. A process that already has [`COMPOSITING_VAR`] set, by the
    /// relaunch or by the person, is never relaunched.
    pub fn failed(&mut self, failure: Failure) -> Option<Action> {
        if self.phase != Phase::Waiting {
            return None;
        }
        self.phase = Phase::Acted;
        let reason = failure.reason();
        let tried = self.start.relaunched.is_some() || self.start.compositing_var.is_some();
        Some(if tried {
            Action::GiveUp { reason }
        } else {
            Action::Relaunch { reason }
        })
    }

    /// The wait of length `waited` ran out.
    pub fn deadline(&mut self, window: Window, waited: Duration) -> Tick {
        if self.phase != Phase::Waiting {
            return Tick::Stop;
        }
        match window {
            Window::Closed => Tick::Stop,
            Window::Hidden => Tick::WaitAgain,
            Window::Shown => self
                .failed(Failure::NoPaint(waited))
                .map_or(Tick::Stop, Tick::Act),
        }
    }
}

/// The error dialog's text: what happened, the log line, what the web
/// process printed, and the variable that fixes it.
pub fn dialog_text(
    start: &Start,
    log_line: &str,
    web_line: Option<&str>,
    egl_override: Option<&str>,
    log_file: &str,
) -> String {
    let tried = match (&start.relaunched, start.compositing_var.as_deref()) {
        (Some(_), _) => format!(
            "TST Desk could not draw its window, and relaunching it with \
             {COMPOSITING_VAR}=1 did not help."
        ),
        (None, Some("1")) => format!(
            "TST Desk could not draw its window. {COMPOSITING_VAR}=1 is already set, \
             so it was not relaunched."
        ),
        (None, value) => format!(
            "TST Desk could not draw its window. {COMPOSITING_VAR} is already set to \
             \"{}\", so it was not relaunched. Set {COMPOSITING_VAR}=1 and start TST Desk \
             again.",
            value.unwrap_or_default()
        ),
    };
    let mut text = format!("{tried}\n\nLog line: {log_line}");
    if let Some(line) = web_line {
        text.push_str(&format!("\n\nWeb process: {line}"));
    }
    match egl_override {
        Some(value) => text.push_str(&format!(
            "\n\n{EGL_VENDOR_VAR} is set to \"{value}\". Unset it and start TST Desk again."
        )),
        None if start.relaunched.is_some() || start.compositing_var.as_deref() == Some("1") => {
            text.push_str(
                "\n\nCheck this computer's graphics drivers and any EGL or WebKit \
                 variables TST Desk is started with.",
            );
        }
        None => {}
    }
    text.push_str(&format!("\n\nThe full log is {log_file}."));
    text
}

#[cfg(test)]
mod tests {
    use super::*;

    const WAIT: Duration = Duration::from_secs(20);

    fn fresh() -> Watch {
        Watch::new(Start::default())
    }

    fn relaunched() -> Watch {
        Watch::new(Start {
            relaunched: Some("the web process crashed".into()),
            compositing_var: Some("1".into()),
        })
    }

    #[test]
    fn ready_in_time_means_no_relaunch() {
        let mut watch = fresh();
        assert!(watch.painted());
        assert_eq!(watch.deadline(Window::Shown, WAIT), Tick::Stop);
        assert!(!watch.painted(), "a second signal is not news");
    }

    #[test]
    fn never_ready_relaunches_once() {
        let mut watch = fresh();
        assert_eq!(
            watch.deadline(Window::Shown, WAIT),
            Tick::Act(Action::Relaunch {
                reason: "no ready signal within 20 s".into()
            })
        );
        assert_eq!(watch.deadline(Window::Shown, WAIT), Tick::Stop);
        assert_eq!(watch.failed(Failure::ProcessDied("crashed")), None);
        assert!(!watch.painted());
    }

    #[test]
    fn a_dead_web_process_relaunches_without_waiting() {
        let mut watch = fresh();
        assert_eq!(
            watch.failed(Failure::ProcessDied("crashed")),
            Some(Action::Relaunch {
                reason: "the web process crashed".into()
            })
        );
        assert_eq!(watch.deadline(Window::Shown, WAIT), Tick::Stop);
    }

    #[test]
    fn still_not_ready_after_the_relaunch_gives_up() {
        let mut silent = relaunched();
        assert_eq!(
            silent.deadline(Window::Shown, WAIT),
            Tick::Act(Action::GiveUp {
                reason: "no ready signal within 20 s".into()
            })
        );
        let mut dead = relaunched();
        assert_eq!(
            dead.failed(Failure::ProcessDied("crashed")),
            Some(Action::GiveUp {
                reason: "the web process crashed".into()
            })
        );
    }

    #[test]
    fn the_relaunch_mark_alone_stops_a_second_relaunch() {
        // Even if the variable were lost on the way.
        let mut watch = Watch::new(Start {
            relaunched: Some("x".into()),
            compositing_var: None,
        });
        assert!(matches!(
            watch.failed(Failure::ProcessDied("crashed")),
            Some(Action::GiveUp { .. })
        ));
    }

    #[test]
    fn a_variable_the_person_set_is_never_relaunched() {
        for value in ["1", "0", ""] {
            let mut watch = Watch::new(Start {
                relaunched: None,
                compositing_var: Some(value.into()),
            });
            assert!(
                matches!(
                    watch.deadline(Window::Shown, WAIT),
                    Tick::Act(Action::GiveUp { .. })
                ),
                "{value:?}"
            );
        }
    }

    #[test]
    fn a_window_that_is_not_shown_is_not_judged() {
        let mut watch = fresh();
        assert_eq!(watch.deadline(Window::Hidden, WAIT), Tick::WaitAgain);
        assert!(matches!(
            watch.deadline(Window::Shown, WAIT),
            Tick::Act(Action::Relaunch { .. })
        ));
        assert_eq!(fresh().deadline(Window::Closed, WAIT), Tick::Stop);
    }

    #[test]
    fn a_web_process_that_dies_after_painting_changes_nothing() {
        let mut watch = fresh();
        watch.painted();
        assert_eq!(watch.failed(Failure::ProcessDied("crashed")), None);
    }

    #[test]
    fn the_dialog_names_the_log_line_the_web_line_and_the_variables() {
        let text = dialog_text(
            relaunched().start(),
            "the web view did not draw (the web process crashed)",
            Some("Could not create default EGL display: EGL_BAD_PARAMETER. Aborting..."),
            Some("/etc/vendor.json"),
            "/data/logs/host.log",
        );
        for want in [
            "WEBKIT_DISABLE_COMPOSITING_MODE=1 did not help",
            "Log line: the web view did not draw (the web process crashed)",
            "Web process: Could not create default EGL display",
            "__EGL_VENDOR_LIBRARY_FILENAMES is set to \"/etc/vendor.json\". Unset it",
            "/data/logs/host.log",
        ] {
            assert!(text.contains(want), "{want}\n{text}");
        }
    }

    #[test]
    fn the_dialog_says_what_to_set_when_the_person_set_something_else() {
        let start = Start {
            relaunched: None,
            compositing_var: Some("0".into()),
        };
        let text = dialog_text(&start, "line", None, None, "log");
        assert!(
            text.contains("Set WEBKIT_DISABLE_COMPOSITING_MODE=1"),
            "{text}"
        );
        assert!(!text.contains("Web process:"), "{text}");
    }
}
