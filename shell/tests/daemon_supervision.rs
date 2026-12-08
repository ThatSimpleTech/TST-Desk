//! End-to-end supervision test (TD-1002, criterion 1).
//!
//! Spawns the real `tstd` daemon through the host's own functions, discovers
//! it via the port file, completes the WebSocket `hello` handshake, then
//! shuts it down cleanly and checks the port file is removed.
//!
//! Running this requires the `core` package to be runnable via uv (the debug
//! `resolve_command` fallback spawns `uv run --directory ../core tstd`).

use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

use futures_util::SinkExt;
use tokio_tungstenite::tungstenite::Message;
use tst_desk_lib::daemon::{
    connect_handshake, kill_spawned_group, live_port_file, parent_pid_argv,
    port_file_belongs_to_spawn, should_spawn_new_daemon, spawn_daemon, spawn_daemon_with,
    wait_for_port_file,
};

// The system clock resolves to 1 µs here, so pid + nanos is not unique:
// tests starting in the same microsecond computed the same data-dir path
// and one test's cleanup() deleted the other's daemon world mid-flight
// (TD-4810). A per-process counter cannot collide.
static DIR_SEQ: AtomicU64 = AtomicU64::new(0);

fn make_dir() -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!(
        "tstd-supervision-{}-{}-{}",
        std::process::id(),
        DIR_SEQ.fetch_add(1, Ordering::SeqCst),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos(),
    ));
    std::fs::create_dir_all(&dir).expect("create data dir");
    dir
}

fn cleanup(dir: &std::path::Path) {
    let _ = std::fs::remove_dir_all(dir);
}

#[tokio::test]
async fn spawns_daemon_connects_via_port_file_and_shuts_down_cleanly() {
    let dir = make_dir();
    let mut child = spawn_daemon(&dir).expect("spawn tstd");
    let pid = child.id().expect("daemon handed over its pid");

    let pf = wait_for_port_file(&dir, pid, Duration::from_secs(30))
        .await
        .expect("daemon should write a port file");

    assert!(
        port_file_belongs_to_spawn(pid, pf.pid),
        "port file pid {} must be spawned {} or a descendant",
        pf.pid,
        pid
    );

    let mut ws = connect_handshake(pf.port, &pf.token)
        .await
        .expect("hello handshake should succeed");

    // Clean shutdown: send `shutdown`, the daemon exits 0 and removes the file.
    // No WS close-ack await — the daemon tears down the connection itself.
    ws.send(Message::Text(r#"{"type":"shutdown"}"#.into()))
        .await
        .expect("send shutdown");
    drop(ws);

    tokio::time::timeout(Duration::from_secs(10), child.wait())
        .await
        .expect("daemon should exit promptly after shutdown")
        .expect("wait on child");

    let after = tokio::fs::try_exists(dir.join("port.json"))
        .await
        .expect("stat port file");
    assert!(!after, "clean shutdown must remove the port file");
    cleanup(&dir);
}

/// A live leftover `tstd` is attached, not spawned again (TD-2902).
#[tokio::test]
async fn attaches_to_live_port_file_without_second_spawn() {
    let dir = make_dir();
    std::fs::write(dir.join("coworker.yaml"), "enabled: true\n").expect("coworker on");
    let mut child = spawn_daemon(&dir).expect("spawn tstd");
    let pid = child.id().expect("daemon handed over its pid");

    let pf = wait_for_port_file(&dir, pid, Duration::from_secs(30))
        .await
        .expect("daemon should write a port file");

    let live = live_port_file(&dir).expect("port.json must name a live listener");
    assert_eq!(live.port, pf.port);
    assert!(!should_spawn_new_daemon(live.pid, true));
    assert_eq!(
        parent_pid_argv(1),
        vec!["--parent-pid".to_string(), "1".to_string()]
    );

    let mut ws = connect_handshake(live.port, &live.token)
        .await
        .expect("attach handshake against the first daemon");
    ws.send(Message::Text(r#"{"type":"shutdown"}"#.into()))
        .await
        .expect("send shutdown");
    drop(ws);

    tokio::time::timeout(Duration::from_secs(10), child.wait())
        .await
        .expect("daemon should exit promptly after shutdown")
        .expect("wait on child");
    cleanup(&dir);
}

/// The packaged sidecar is a bootloader that stays alive and spawns the
/// real daemon as a child (TD-1304). A shell wrapper that *doesn't* exec
/// is that shape: the host's child pid is the wrapper, the port file names
/// the grandchild. Exact-pid matching would time out; descendant matching
/// must attach, and group-kill must reap both. The wrapper argv is passed
/// explicitly via [`spawn_daemon_with`] — pointing process-wide TSTD_PATH
/// at it raced sibling tests' spawns under parallel threads (TD-4810).
#[cfg(unix)]
#[tokio::test]
async fn onefile_shape_attaches_and_group_kill_reaps_grandchild() {
    use std::os::unix::fs::PermissionsExt;

    let core = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("repo root")
        .join("core");
    let tstd = core.join(".venv").join("bin").join("tstd");
    assert!(
        tstd.exists(),
        "dev tstd missing at {}; run `uv sync` in core/",
        tstd.display()
    );

    let dir = make_dir();
    let wrapper = dir.join("tstd-wrapper");
    // No `exec`: the wrapper stays the host's child, tstd is the grandchild.
    std::fs::write(&wrapper, format!("#!/bin/sh\n{} \"$@\"\n", tstd.display()))
        .expect("write wrapper");
    std::fs::set_permissions(&wrapper, std::fs::Permissions::from_mode(0o755))
        .expect("chmod wrapper");

    let mut child =
        spawn_daemon_with(&dir, &[wrapper.display().to_string()]).expect("spawn wrapper");
    let spawned = child.id().expect("wrapper handed over its pid");

    let pf = wait_for_port_file(&dir, spawned, Duration::from_secs(30))
        .await
        .expect("descendant port file must be accepted");
    assert_ne!(
        pf.pid, spawned,
        "wrapper must stay parent so the port file names a grandchild"
    );
    assert!(
        port_file_belongs_to_spawn(spawned, pf.pid),
        "grandchild {} must belong to wrapper {}",
        pf.pid,
        spawned
    );

    // Handshake proves the listener is the one we accepted.
    let ws = connect_handshake(pf.port, &pf.token)
        .await
        .expect("hello handshake against the grandchild");
    drop(ws);

    kill_spawned_group(spawned);
    let _ = tokio::time::timeout(Duration::from_secs(5), child.wait()).await;

    // The wrapper exits before init/subreaper finishes reaping the SIGKILLed
    // grandchild; `kill -0` still succeeds on a zombie until it is reaped.
    let deadline = tokio::time::Instant::now() + Duration::from_secs(1);
    let mut grandchild_alive = true;
    while tokio::time::Instant::now() < deadline {
        grandchild_alive = std::process::Command::new("kill")
            .args(["-0", &pf.pid.to_string()])
            .stderr(std::process::Stdio::null())
            .status()
            .map(|s| s.success())
            .unwrap_or(false);
        if !grandchild_alive {
            break;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    assert!(
        !grandchild_alive,
        "group kill must reap the grandchild (pid {})",
        pf.pid
    );

    cleanup(&dir);
}
