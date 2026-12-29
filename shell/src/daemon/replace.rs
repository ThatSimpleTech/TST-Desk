//! An engine of another version gives way to this app's own (TD-5603).
//!
//! An engine can outlive its window, so an app that was updated meanwhile
//! finds the engine of the version before. It is asked to stop, and this
//! app's engine starts in its place; there is never one beside the other.
//! No work is lost for it. An engine that names its version stops each turn
//! before its next model call, and the next engine goes on with them. One
//! that doesn't name it can't do that, so its work is waited for.

use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use tokio_tungstenite::tungstenite::Message;

use super::daemon_pid::{command_line, pid_is_alive};
use super::{greet, working, ConnInfo};

/// This app's version. An engine of the same build says the same.
pub(crate) const VERSION: &str = env!("CARGO_PKG_VERSION");

/// The longest wait that one `drain` may ask for. It is asked again after.
const STEP_WAIT: Duration = Duration::from_secs(600);
/// New turns are held back this much longer, until the shutdown arrives.
const HOLD: Duration = Duration::from_secs(30);
/// Between two looks at an engine that can't stop between two steps.
const LOOK_EVERY: Duration = Duration::from_secs(5);
/// What an engine may take for an answer that needs no waiting.
const ANSWER_TIME: Duration = Duration::from_secs(10);

/// Whether nobody else looks after an engine that doesn't say that it
/// outlives its window: `tst` started it, or its window is gone. False when
/// that can't be told: a living window would only start the same one again.
pub(super) async fn nobody_has_it(pid: u32) -> bool {
    let line = tokio::task::spawn_blocking(move || command_line(pid)).await;
    match line.ok().flatten() {
        Some(line) => started_by(&line).map_or(true, |window| !pid_is_alive(window)),
        None => false,
    }
}

/// The window in `--parent-pid <pid>`.
fn started_by(command_line: &str) -> Option<u32> {
    let mut words = command_line.split_whitespace();
    words.find(|word| *word == "--parent-pid")?;
    words.next()?.parse().ok()
}

/// Resolves when the engine can be stopped and no work is lost by it.
pub(crate) async fn ready(engine: &ConnInfo) {
    let mut idle = 0;
    loop {
        let looked = if engine.engine_version.is_some() {
            between_steps(engine).await
        } else {
            // Twice, for the moment between two turns of one run.
            match working::count(engine).await {
                Ok(0) => idle += 1,
                Ok(_) => idle = 0,
                Err(e) => log::debug!("the old engine did not say what is running: {e}"),
            }
            if idle < 2 {
                Ok(false)
            } else {
                still_idle(engine).await
            }
        };
        match looked {
            Ok(true) => return,
            Ok(false) => {}
            Err(e) => log::warn!("the engine did not say whether it can stop: {e}"),
        }
        tokio::time::sleep(LOOK_EVERY).await;
    }
}

/// Every turn stops before its next model call. The engine answers when none
/// is in the middle of a step any more.
async fn between_steps(engine: &ConnInfo) -> Result<bool, String> {
    drain(engine, STEP_WAIT, HOLD, true).await.map(|n| n == 0)
}

/// Holds new turns back and looks once more; lets them through again when one
/// has begun meanwhile.
async fn still_idle(engine: &ConnInfo) -> Result<bool, String> {
    if drain(engine, Duration::ZERO, HOLD, false).await? == 0 {
        return Ok(true);
    }
    release(engine).await;
    Ok(false)
}

/// New turns are taken again.
pub(crate) async fn release(engine: &ConnInfo) {
    if let Err(e) = drain(engine, Duration::ZERO, Duration::ZERO, false).await {
        log::warn!("the hold on new turns ends by itself: {e}");
    }
}

/// How many turns are still at work when the engine answers.
async fn drain(
    engine: &ConnInfo,
    wait: Duration,
    hold: Duration,
    between_steps: bool,
) -> Result<usize, String> {
    let mut ask = serde_json::json!({
        "type": "drain", "timeout_s": wait.as_secs(), "hold_s": hold.as_secs(),
    });
    if between_steps {
        ask["between_steps"] = true.into();
    }
    let answer = async {
        let (mut ws, _) = greet(engine.port, &engine.token).await?;
        ws.send(Message::Text(ask.to_string().into()))
            .await
            .map_err(|e| e.to_string())?;
        while let Some(frame) = ws.next().await {
            let Message::Text(text) = frame.map_err(|e| e.to_string())? else {
                continue;
            };
            let Ok(event) = serde_json::from_str::<serde_json::Value>(text.as_str()) else {
                continue;
            };
            match event["type"].as_str() {
                Some("drain_result") => {
                    return Ok(event["running"].as_array().map_or(0, Vec::len));
                }
                Some("error") => return Err(event["message"].to_string()),
                _ => {}
            }
        }
        Err("the connection closed".to_string())
    };
    tokio::time::timeout(wait + ANSWER_TIME, answer)
        .await
        .map_err(|_| "no answer".to_string())?
}

#[cfg(test)]
mod tests {
    use super::started_by;

    #[test]
    fn the_window_that_started_an_engine_is_on_its_command_line() {
        let line =
            "/usr/libexec/tst-desk/engine/tstd --data-dir /home/a b --parent-pid 412 --outlive";
        assert_eq!(started_by(line), Some(412));
        assert_eq!(started_by("python -m tstd.daemon --data-dir /home/a"), None);
        assert_eq!(started_by("tstd --parent-pid"), None);
    }
}
