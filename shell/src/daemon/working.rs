//! How many agents would lose their work if this host quit now (TD-5583).

use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use tokio_tungstenite::tungstenite::Message;

use super::{connect_handshake, ConnInfo, DaemonHandle};

/// A person who quits waits no longer than this for an engine that is silent.
const ANSWER_TIME: Duration = Duration::from_secs(3);

impl DaemonHandle {
    /// Agents in the middle of a turn that end with this host. `None` when
    /// none can be lost (the engine is another window's) or it did not say.
    pub(crate) async fn work_at_stake(&self) -> Option<usize> {
        self.child_pid()?;
        let conn = self.conn_info()?;
        let working = tokio::time::timeout(ANSWER_TIME, count(&conn)).await;
        match working {
            Ok(Ok(count)) => Some(count),
            Ok(Err(e)) => {
                log::warn!("quit: tstd did not say what is running: {e}");
                None
            }
            Err(_) => {
                log::warn!("quit: tstd did not say in {ANSWER_TIME:?} what is running");
                None
            }
        }
    }
}

impl DaemonHandle {
    /// What the scheduled jobs of this computer are asked to do. They don't
    /// run while the app is quit (TD-5603).
    pub(crate) async fn scheduled_jobs(&self) -> Vec<String> {
        let Some(conn) = self.conn_info() else {
            return Vec::new();
        };
        let asked = ask(&conn, "list_jobs", "job_list");
        match tokio::time::timeout(ANSWER_TIME, asked).await {
            Ok(Ok(list)) => jobs_ahead(&list),
            _ => Vec::new(),
        }
    }
}

fn jobs_ahead(list: &serde_json::Value) -> Vec<String> {
    let rows = list["jobs"].as_array().map(Vec::as_slice).unwrap_or(&[]);
    rows.iter()
        .filter(|job| job["paused"] != true && !job["next_run"].is_null())
        .filter_map(|job| job["instruction"].as_str().map(String::from))
        .collect()
}

/// The agents of this computer that are in the middle of a turn.
pub(super) async fn count(engine: &ConnInfo) -> Result<usize, String> {
    let list = ask(engine, "list_sessions", "session_list").await?;
    Ok(count_working(&list))
}

/// The engine's *answer* to a question without further fields.
async fn ask(engine: &ConnInfo, question: &str, answer: &str) -> Result<serde_json::Value, String> {
    let mut ws = connect_handshake(engine.port, &engine.token).await?;
    let question = serde_json::json!({ "type": question }).to_string();
    ws.send(Message::Text(question.into()))
        .await
        .map_err(|e| e.to_string())?;
    while let Some(frame) = ws.next().await {
        let Message::Text(text) = frame.map_err(|e| e.to_string())? else {
            continue;
        };
        let Ok(event) = serde_json::from_str::<serde_json::Value>(text.as_str()) else {
            continue;
        };
        if event["type"] == answer {
            return Ok(event);
        }
    }
    Err("the connection closed".into())
}

/// `busy` is a turn in flight. Not counted: another computer's chats, which
/// go on there, and a chat that waits for its model server, which goes on by
/// itself after the next start.
fn count_working(list: &serde_json::Value) -> usize {
    let Some(rows) = list["sessions"].as_array() else {
        return 0;
    };
    rows.iter()
        .filter(|row| {
            row["busy"] == true && row["machine"].is_null() && row["waiting_for_server"] != true
        })
        .count()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_the_jobs_that_would_have_run() {
        let list = serde_json::json!({"type": "job_list", "jobs": [
            {"id": "1", "instruction": "Check the backups", "next_run": "2026-01-02T09:00:00Z", "paused": false},
            {"id": "2", "instruction": "Switched off", "next_run": "2026-01-02T09:00:00Z", "paused": true},
            {"id": "3", "instruction": "Ran once", "next_run": null, "paused": false},
        ]});
        assert_eq!(jobs_ahead(&list), ["Check the backups"]);
        assert!(jobs_ahead(&serde_json::json!({"type": "job_list"})).is_empty());
    }

    #[test]
    fn counts_the_turns_that_would_be_cut_off() {
        let list = serde_json::json!({"type": "session_list", "sessions": [
            {"session_id": "a", "state": "running", "busy": true, "machine": null},
            {"session_id": "b", "state": "running", "busy": false},
            {"session_id": "c", "state": "awaiting_approval", "busy": true},
            {"session_id": "d:tower", "state": "running", "busy": true, "machine": "tower"},
            {"session_id": "e", "state": "running", "busy": true, "waiting_for_server": true},
        ]});
        assert_eq!(count_working(&list), 2);
        assert_eq!(
            count_working(&serde_json::json!({"type": "session_list"})),
            0
        );
    }
}
