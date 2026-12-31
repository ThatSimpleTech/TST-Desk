//! Waiting for the daemon this window spawned, or for another window's
//! (TD-5510).

use std::future::Future;
use std::path::Path;
use std::time::Duration;

use super::daemon_pid::{pid_is_alive, port_file_is_unrelated};
use super::{live_port_file, read_beat, wait_for_port_file, PortFile};

const LOOK_EVERY: Duration = Duration::from_millis(250);

/// How a start ended.
#[derive(Debug)]
pub(super) enum Start<S> {
    /// The daemon this window spawned is listening.
    Ours(PortFile),
    /// Another window's daemon took the data folder first, and answered.
    /// One daemon runs per folder, so the one this window spawned gives up.
    Another(PortFile, S),
}

pub(super) async fn wait_for_daemon<S, F>(
    dir: &Path,
    spawned: u32,
    timeout: Duration,
    connect: impl Fn(PortFile) -> F,
) -> Result<Start<S>, String>
where
    F: Future<Output = Result<S, String>>,
{
    tokio::select! {
        ours = wait_for_port_file(dir, spawned, timeout) => ours.map(Start::Ours),
        (theirs, joined) = another_daemon(dir, spawned, connect) => {
            Ok(Start::Another(theirs, joined))
        }
    }
}

/// An engine from before `--outlive` ends with this status and says so in its
/// log: it knows no such option (TD-5603).
const USAGE: i32 = 2;
pub(super) const REFUSED_AN_OPTION: &str = "tstd does not know an option it was started with";

/// Resolves once the daemon this window spawned has ended without listening.
/// The host waited half a minute for it all the same (TD-5583). While another
/// daemon is at work in the folder, ours only gave way to it.
pub(super) async fn ended(dir: &Path, child: &mut tokio::process::Child) -> String {
    let status = match child.wait().await {
        Ok(status) if status.code() == Some(USAGE) => return REFUSED_AN_OPTION.into(),
        Ok(status) => status.to_string(),
        Err(e) => e.to_string(),
    };
    while live_port_file(dir).is_some()
        || read_beat(dir)
            .await
            .is_some_and(|(pid, _)| pid_is_alive(pid))
    {
        tokio::time::sleep(LOOK_EVERY).await;
    }
    format!("tstd ended while it was starting ({status})")
}

/// The daemon in the port file, once it answers, when it is not *spawned*
/// or its child. A crash can leave a port file whose pid now belongs to some
/// other program, so a process that is running is not yet a daemon.
async fn another_daemon<S, F>(
    dir: &Path,
    spawned: u32,
    connect: impl Fn(PortFile) -> F,
) -> (PortFile, S)
where
    F: Future<Output = Result<S, String>>,
{
    loop {
        if let Some(found) = live_port_file(dir) {
            if port_file_is_unrelated(spawned, found.pid) {
                match connect(found.clone()).await {
                    Ok(joined) => return (found, joined),
                    Err(e) => log::debug!("pid {} did not answer: {e}", found.pid),
                }
            }
        }
        tokio::time::sleep(LOOK_EVERY).await;
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::super::{
        acquire_daemon_with, kill_spawned_group, spawn_daemon_with, start_or_join, ChildWatch,
    };
    use super::*;
    use futures_util::{SinkExt, StreamExt};
    use std::future::pending;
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

    fn write_port_file(dir: &Path, pid: u32, port: u16) {
        let text = format!(r#"{{"pid": {pid}, "port": {port}, "token": "t"}}"#);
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
        write_port_file(&dir, theirs.id(), 4242);
        let answers = |pf: PortFile| async move { Ok(pf.port) };
        let start = wait_for_daemon(&dir, ours.id(), Duration::from_secs(3), answers).await;
        end(ours);
        let theirs = end(theirs);
        assert!(matches!(start, Ok(Start::Another(pf, 4242)) if pf.pid == theirs));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn a_crashed_daemons_file_is_not_another_window() {
        let dir = data_dir("crashed");
        let ours = daemon();
        let pid = ours.id();
        write_port_file(&dir, end(daemon()), 4242);
        let answers = |_| async { Ok(()) };
        let wait = wait_for_daemon(&dir, pid, Duration::from_secs(5), answers);
        let listen = async {
            tokio::time::sleep(Duration::from_millis(600)).await;
            write_port_file(&dir, pid, 4242);
        };
        let (start, ()) = tokio::join!(wait, listen);
        end(ours);
        assert!(matches!(start, Ok(Start::Ours(pf)) if pf.pid == pid));
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// The crashed daemon's pid was given to a program that is no daemon.
    #[tokio::test]
    async fn a_process_that_does_not_answer_is_not_joined() {
        let dir = data_dir("silent");
        let (ours, silent) = (daemon(), daemon());
        let pid = ours.id();
        write_port_file(&dir, silent.id(), 4242);
        let refuses = |_| async { Err::<(), _>("refused".to_string()) };
        let wait = wait_for_daemon(&dir, pid, Duration::from_secs(5), refuses);
        let listen = async {
            tokio::time::sleep(Duration::from_millis(600)).await;
            write_port_file(&dir, pid, 4242);
        };
        let (start, ()) = tokio::join!(wait, listen);
        end(ours);
        end(silent);
        assert!(matches!(start, Ok(Start::Ours(pf)) if pf.pid == pid));
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// EN-89: an engine that ends at once was waited for as long as a slow one.
    #[tokio::test]
    async fn a_daemon_that_ended_is_not_waited_for() {
        let dir = data_dir("ended");
        let ends = || {
            let argv = ["/bin/sh", "-c", "exit 3"].map(String::from);
            spawn_daemon_with(&dir, &argv).unwrap()
        };
        let began = std::time::Instant::now();
        let Err(why) = start_or_join(&dir, ends(), pending()).await else {
            panic!("nobody listens");
        };
        assert!(why.contains("exit status: 3"), "{why}");
        assert!(
            began.elapsed() < Duration::from_secs(15),
            "{:?}",
            began.elapsed()
        );

        // It gave way to another window's daemon that does not listen yet.
        let other = daemon();
        let beat = format!(r#"{{"pid": {}, "progress": 1}}"#, other.id());
        std::fs::write(dir.join("starting.json"), beat).unwrap();
        let wait = start_or_join(&dir, ends(), pending());
        assert!(tokio::time::timeout(Duration::from_secs(3), wait)
            .await
            .is_err());
        end(other);
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// The port of a daemon that answers the first window.
    async fn answers_once() -> (u16, tokio::task::JoinHandle<()>) {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let serve = tokio::spawn(async move {
            let (stream, _) = listener.accept().await.unwrap();
            let mut peer = tokio_tungstenite::accept_async(stream).await.unwrap();
            let _hello = peer.next().await;
            let ack = r#"{"type":"hello_ack"}"#;
            peer.send(ack.into()).await.unwrap();
            while let Some(Ok(_)) = peer.next().await {}
        });
        (port, serve)
    }

    /// After a crash the port file stays, and here its pid was given away.
    #[tokio::test]
    async fn a_port_file_that_nobody_answers_does_not_stop_the_start() {
        let dir = data_dir("left");
        let closed = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let nobody = closed.local_addr().unwrap().port();
        drop(closed);
        let other = daemon();
        write_port_file(&dir, other.id(), nobody);
        let (port, serve) = answers_once().await;
        let listens = format!(
            r#"echo "{{\"pid\": $$, \"port\": {port}, \"token\": \"t\"}}" > "$1/port.json"; exec sleep 30"#
        );
        let argv = ["/bin/sh", "-c", &listens].map(String::from);
        let spawn = |dir: &Path| spawn_daemon_with(dir, &argv);
        let started = acquire_daemon_with(&dir, spawn, pending()).await;
        end(other);
        let Ok((ChildWatch::Spawned { .. }, _, _, pid)) = &started else {
            panic!("our daemon did not start");
        };
        kill_spawned_group(*pid);
        drop(started);
        let _ = serve.await;
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// Killing it leaves the folder that the packaged daemon unpacked.
    #[tokio::test]
    async fn joining_leaves_the_daemon_we_spawned_to_quit_by_itself() {
        let dir = data_dir("joined");
        let (port, serve) = answers_once().await;
        let theirs = daemon();
        write_port_file(&dir, theirs.id(), port);
        // spawn_daemon_with adds `--data-dir <dir>`: $0 and $1 here.
        let gives_up = r#"sleep 1; : > "$1/quit-by-itself""#;
        let argv = ["/bin/sh", "-c", gives_up].map(String::from);
        let ours = spawn_daemon_with(&dir, &argv).unwrap();
        let joined = start_or_join(&dir, ours, pending()).await;
        let quit = dir.join("quit-by-itself");
        assert!(!quit.exists(), "it waited for ours before joining");
        for _ in 0..100 {
            if quit.exists() {
                break;
            }
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
        let theirs = end(theirs);
        assert!(matches!(joined, Ok((ChildWatch::Attached, _, _, pid)) if pid == theirs));
        assert!(quit.exists(), "ours was killed");
        drop(joined);
        let _ = serve.await;
        let _ = std::fs::remove_dir_all(&dir);
    }
}
