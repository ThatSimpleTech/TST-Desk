//! Waiting for the daemon this window spawned, or for another window's
//! (TD-5510).

use std::path::Path;
use std::time::Duration;

use super::daemon_pid::port_file_is_unrelated;
use super::{live_port_file, wait_for_port_file, PortFile};

const LOOK_EVERY: Duration = Duration::from_millis(250);

/// How a start ended.
#[derive(Debug)]
pub(super) enum Start {
    /// The daemon this window spawned is listening.
    Ours(PortFile),
    /// Another window's daemon took the data folder first. One daemon runs
    /// per folder, so the one this window spawned will never listen.
    Another(PortFile),
}

pub(super) async fn wait_for_daemon(
    dir: &Path,
    spawned: u32,
    timeout: Duration,
) -> Result<Start, String> {
    tokio::select! {
        ours = wait_for_port_file(dir, spawned, timeout) => ours.map(Start::Ours),
        theirs = another_daemon(dir, spawned) => Ok(Start::Another(theirs)),
    }
}

/// The port file of a running daemon that is certainly not *spawned* or its
/// child: the one this window spawned is stopped when this returns.
async fn another_daemon(dir: &Path, spawned: u32) -> PortFile {
    loop {
        if let Some(found) = live_port_file(dir) {
            if port_file_is_unrelated(spawned, found.pid) {
                return found;
            }
        }
        tokio::time::sleep(LOOK_EVERY).await;
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::process::{Child, Command};

    /// A process to stand for a daemon, and a data folder.
    fn daemon() -> Child {
        Command::new("sleep").arg("30").spawn().unwrap()
    }

    fn data_dir(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("tst-5510-{name}-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn write_port_file(dir: &Path, pid: u32) {
        let text = format!(r#"{{"pid": {pid}, "port": 4242, "token": "t"}}"#);
        std::fs::write(dir.join("port.json"), text).unwrap();
    }

    fn end(mut child: Child) -> u32 {
        let _ = child.kill();
        let _ = child.wait();
        child.id()
    }

    #[tokio::test]
    async fn a_window_that_lost_the_folder_joins_the_other_windows_daemon() {
        let dir = data_dir("lost");
        let (ours, theirs) = (daemon(), daemon());
        write_port_file(&dir, theirs.id());
        let start = wait_for_daemon(&dir, ours.id(), Duration::from_secs(3)).await;
        end(ours);
        let theirs = end(theirs);
        assert!(matches!(start, Ok(Start::Another(pf)) if pf.pid == theirs));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn a_crashed_daemons_file_is_not_another_window() {
        let dir = data_dir("crashed");
        let ours = daemon();
        let pid = ours.id();
        write_port_file(&dir, end(daemon()));
        let wait = wait_for_daemon(&dir, pid, Duration::from_secs(5));
        let listen = async {
            tokio::time::sleep(Duration::from_millis(600)).await;
            write_port_file(&dir, pid);
        };
        let (start, ()) = tokio::join!(wait, listen);
        end(ours);
        assert!(matches!(start, Ok(Start::Ours(pf)) if pf.pid == pid));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
