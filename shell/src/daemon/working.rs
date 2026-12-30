//! How many agents would lose their work if this host quit now (TD-5583).

use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use tokio_tungstenite::tungstenite::Message;

use super::{connect_handshake, live_port_file, ConnInfo, DaemonHandle, DaemonStatus};

/// A person who quits waits no longer than this for an engine that is silent.
const ANSWER_TIME: Duration = Duration::from_secs(3);

/// What ends with this host.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum AtStake {
    /// So many agents in the middle of a turn. None of them when the engine is
    /// another window's.
    Agents(usize),
    /// The engine didn't say: there may be some (TD-5611).
    Unknown,
}

impl DaemonHandle {
    pub(crate) async fn work_at_stake(&self) -> AtStake {
        match self.count(count_working).await {
            Ok(agents) => AtStake::Agents(agents.unwrap_or(0)),
            Err(Silent) => AtStake::Unknown,
        }
    }

    /// The same, and the chats that wait for their model server. They go on
    /// after the next start, so a quit loses nothing of them; but an app that
    /// promised to quit when the work is done is not done before them. `None`
    /// when the engine is another window's, or did not say.
    pub(crate) async fn work_to_finish(&self) -> Option<usize> {
        self.count(count_unfinished).await.ok().flatten()
    }

    /// `None`: the engine is another window's, or there is none.
    async fn count(
        &self,
        count: fn(&serde_json::Value) -> usize,
    ) -> Result<Option<usize>, Silent> {
        let asked = async {
            if live_port_file(&self.data_dir).is_some() {
                // Quit in the first moment of the app: the engine that is
                // being greeted may be one that a crashed window left at its
                // work.
                let mut status = self.status_rx.clone();
                let _ = status.wait_for(|s| *s != DaemonStatus::Starting).await;
            }
            self.child_pid()?;
            let conn = self.conn_info()?;
            Some(ask(&conn, "list_sessions", "session_list").await)
        };
        match tokio::time::timeout(ANSWER_TIME, asked).await {
            Ok(None) => Ok(None),
            Ok(Some(Ok(list))) => Ok(Some(count(&list))),
            Ok(Some(Err(e))) => {
                log::warn!("quit: tstd did not say what is running: {e}");
                Err(Silent)
            }
            Err(_) => {
                log::warn!("quit: tstd did not say in {ANSWER_TIME:?} what is running");
                Err(Silent)
            }
        }
    }
}

/// The engine of this host did not say what it does.
struct Silent;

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

/// `busy` is a turn in flight, or an unattended run between two of its turns.
/// Not counted: another computer's chats, which go on there.
fn at_work(list: &serde_json::Value) -> impl Iterator<Item = &serde_json::Value> {
    let rows = list["sessions"].as_array().map(Vec::as_slice);
    rows.unwrap_or(&[])
        .iter()
        .filter(|row| row["busy"] == true && row["machine"].is_null())
}

/// Not counted either: a chat that waits for its model server, which goes on
/// by itself after the next start.
fn count_working(list: &serde_json::Value) -> usize {
    at_work(list)
        .filter(|row| row["waiting_for_server"] != true)
        .count()
}

fn count_unfinished(list: &serde_json::Value) -> usize {
    at_work(list).count()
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
        // "Keep working" waits for the one whose server is away, too.
        assert_eq!(count_unfinished(&list), 3);
        assert_eq!(
            count_working(&serde_json::json!({"type": "session_list"})),
            0
        );
    }
}
