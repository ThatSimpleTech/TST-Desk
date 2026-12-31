//! Process-tree helpers for daemon supervision (TD-1304).
//!
//! PyInstaller's `--onefile` sidecar is a bootloader that spawns the real
//! daemon as a child. The port file names the listener (`os.getpid()`), not
//! the bootloader the host spawned. Matching on exact equality then times
//! out, restarts, and leaves the grandchild listening.
//!
//! The host therefore accepts a port-file pid that is the spawned child
//! *or a live descendant of it*, and reaps the whole process group.

use std::collections::HashSet;

/// True when `candidate` is `spawned` or a descendant of it.
///
/// `parent_of` is injected so the walk is unit-testable without a real
/// process tree. Cycles and a missing parent stop the walk (refuse).
pub fn pid_is_spawned_or_descendant(
    spawned: u32,
    candidate: u32,
    parent_of: impl Fn(u32) -> Option<u32>,
) -> bool {
    if spawned == 0 || candidate == 0 {
        return false;
    }
    if candidate == spawned {
        return true;
    }
    let mut seen = HashSet::new();
    let mut cur = candidate;
    while seen.insert(cur) {
        match parent_of(cur) {
            Some(p) if p == spawned => return true,
            Some(p) if p == 0 || p == cur => return false,
            Some(p) => cur = p,
            None => return false,
        }
    }
    false
}

/// True when every parent of `candidate` was read and none is `spawned`.
///
/// Not the opposite of [`pid_is_spawned_or_descendant`]: a parent that
/// cannot be read makes both false, and the caller looks again.
/// `quit` says that a process is gone, which ends the line of parents on
/// Windows: a process there keeps the pid of a parent that has quit.
pub fn pid_is_unrelated(
    spawned: u32,
    candidate: u32,
    parent_of: impl Fn(u32) -> Option<u32>,
    quit: impl Fn(u32) -> bool,
) -> bool {
    if spawned == 0 || candidate == 0 {
        return false;
    }
    let mut seen = HashSet::new();
    let mut cur = candidate;
    while cur != spawned {
        if cur == 0 || !seen.insert(cur) {
            return true;
        }
        match parent_of(cur) {
            Some(parent) => cur = parent,
            None => return cur != candidate && quit(cur),
        }
    }
    false
}

/// Parent pid of `pid`, 0 for a process without one, or `None` if it
/// cannot be read (dead, or no platform support). Used by
/// [`port_file_belongs_to_spawn`] and [`port_file_is_unrelated`].
pub fn parent_pid(pid: u32) -> Option<u32> {
    parent_pid_impl(pid)
}

/// Read from the system: a `ps` for each process above another adds up to more
/// than a second on a full computer.
#[cfg(target_os = "linux")]
fn parent_pid_impl(pid: u32) -> Option<u32> {
    let status = std::fs::read(format!("/proc/{pid}/status")).ok()?;
    let status = String::from_utf8_lossy(&status);
    let parent = status.lines().find_map(|line| line.strip_prefix("PPid:"))?;
    parent.trim().parse().ok()
}

#[cfg(all(unix, not(target_os = "linux")))]
fn parent_pid_impl(pid: u32) -> Option<u32> {
    let output = std::process::Command::new("ps")
        .args(["-o", "ppid=", "-p", &pid.to_string()])
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    String::from_utf8_lossy(&output.stdout).trim().parse().ok()
}

#[cfg(windows)]
fn parent_pid_impl(pid: u32) -> Option<u32> {
    wmic_parent(pid).or_else(|| powershell_parent(pid))
}

#[cfg(windows)]
fn wmic_parent(pid: u32) -> Option<u32> {
    // Older images still have wmic. Current GitHub `windows-latest` does not.
    let output = std::process::Command::new("wmic")
        .args([
            "process",
            &format!("where processid={pid}"),
            "get",
            "parentprocessid",
        ])
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let text = String::from_utf8_lossy(&output.stdout);
    for line in text.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.eq_ignore_ascii_case("ParentProcessId") {
            continue;
        }
        return trimmed.parse().ok();
    }
    None
}

#[cfg(windows)]
fn powershell_parent(pid: u32) -> Option<u32> {
    let output = std::process::Command::new("powershell")
        .args([
            "-NoProfile",
            "-Command",
            &format!("(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').ParentProcessId"),
        ])
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    String::from_utf8_lossy(&output.stdout).trim().parse().ok()
}

#[cfg(not(any(unix, windows)))]
fn parent_pid_impl(_pid: u32) -> Option<u32> {
    None
}

/// Whether a port-file pid is the process the host spawned, or a
/// descendant of it (the PyInstaller onefile shape).
pub fn port_file_belongs_to_spawn(spawned_pid: u32, file_pid: u32) -> bool {
    pid_is_spawned_or_descendant(spawned_pid, file_pid, parent_pid)
}

/// Whether a port-file pid is certainly not the process the host spawned
/// or a descendant of it (TD-5510).
pub fn port_file_is_unrelated(spawned_pid: u32, file_pid: u32) -> bool {
    pid_is_unrelated(spawned_pid, file_pid, parent_pid, |pid| {
        cfg!(windows) && !pid_may_be_alive(pid)
    })
}

/// True when `pid` is a live process. Used to attach to a leftover
/// `tstd` instead of spawning a second one (TD-2902).
pub fn pid_is_alive(pid: u32) -> bool {
    if pid == 0 {
        return false;
    }
    pid_is_alive_impl(pid)
}

#[cfg(unix)]
fn pid_is_alive_impl(pid: u32) -> bool {
    std::process::Command::new("kill")
        .args(["-0", &pid.to_string()])
        .stderr(std::process::Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

#[cfg(windows)]
fn pid_is_alive_impl(pid: u32) -> bool {
    pid_is_listed(pid).unwrap_or(false)
}

/// `None` when tasklist could not say.
#[cfg(windows)]
fn pid_is_listed(pid: u32) -> Option<bool> {
    use std::os::windows::process::CommandExt;
    // The update folders are looked at while the app is in use (TD-5510):
    // without this a console window flashes each time.
    const NO_WINDOW: u32 = 0x0800_0000;
    let output = std::process::Command::new("tasklist")
        .args(["/FI", &format!("PID eq {pid}"), "/NH"])
        .creation_flags(NO_WINDOW)
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let text = String::from_utf8_lossy(&output.stdout);
    let pid_s = pid.to_string();
    Some(text.split_whitespace().any(|tok| tok == pid_s))
}

#[cfg(not(any(unix, windows)))]
fn pid_is_alive_impl(_pid: u32) -> bool {
    false
}

/// False only when the system says that no process has this pid. For a
/// caller that deletes what a process may still need (TD-5510):
/// [`pid_is_alive`] is also false when the check itself failed.
pub fn pid_may_be_alive(pid: u32) -> bool {
    #[cfg(unix)]
    {
        let Some(pid) = libc::pid_t::try_from(pid).ok().filter(|pid| *pid > 0) else {
            return false;
        };
        // SAFETY: signal 0 only asks whether the process exists.
        let found = unsafe { libc::kill(pid, 0) } == 0;
        found || std::io::Error::last_os_error().raw_os_error() != Some(libc::ESRCH)
    }
    #[cfg(windows)]
    {
        pid != 0 && pid_is_listed(pid).unwrap_or(true)
    }
    #[cfg(not(any(unix, windows)))]
    {
        pid != 0
    }
}

/// The process that an engine which outlived its window is watched and stopped
/// by (TD-5603). The port file names the engine itself. A packaged one has the
/// bootloader before it, which started the group and quits last.
pub(super) fn leader_of(engine: u32) -> u32 {
    #[cfg(unix)]
    {
        let pid = libc::pid_t::try_from(engine).unwrap_or(0);
        // SAFETY: getpgid only reads.
        let leader = u32::try_from(unsafe { libc::getpgid(pid) }).unwrap_or(0);
        if pid > 1 && leader > 1 && pid_is_alive(leader) {
            return leader;
        }
    }
    engine
}

/// What a process was started with, in one line. `None` when it can't be read.
#[cfg(unix)]
pub(super) fn command_line(pid: u32) -> Option<String> {
    let output = std::process::Command::new("ps")
        .args(["-ww", "-o", "args=", "-p", &pid.to_string()])
        .output()
        .ok()?;
    let line = String::from_utf8_lossy(&output.stdout).trim().to_string();
    (output.status.success() && !line.is_empty()).then_some(line)
}

#[cfg(windows)]
pub(super) fn command_line(pid: u32) -> Option<String> {
    use std::os::windows::process::CommandExt;
    const NO_WINDOW: u32 = 0x0800_0000;
    let output = std::process::Command::new("powershell")
        .args([
            "-NoProfile",
            "-Command",
            &format!("(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"),
        ])
        .creation_flags(NO_WINDOW)
        .output()
        .ok()?;
    let line = String::from_utf8_lossy(&output.stdout).trim().to_string();
    (output.status.success() && !line.is_empty()).then_some(line)
}

#[cfg(not(any(unix, windows)))]
pub(super) fn command_line(_pid: u32) -> Option<String> {
    None
}

/// Put the child in its own process group so a later group-kill reaps
/// bootloader and grandchild together. No-op on Windows — [`kill_spawned_group`]
/// uses `taskkill /T` there instead.
pub fn apply_process_group(cmd: &mut tokio::process::Command) {
    #[cfg(unix)]
    {
        cmd.process_group(0);
    }
    let _ = cmd;
}

/// Ask the spawned tree to exit. Unix: SIGTERM to the process group
/// (TD-4842 runs the daemon's graceful shutdown on that signal).
/// Windows: `taskkill /T` without `/F`. Missing processes are fine.
/// The forceful path is [`kill_spawned_group`].
pub fn term_spawned_group(leader_pid: u32) {
    if leader_pid == 0 {
        return;
    }
    #[cfg(unix)]
    signal_group(leader_pid, libc::SIGTERM);
    #[cfg(windows)]
    {
        let _ = std::process::Command::new("taskkill")
            .args(["/PID", &leader_pid.to_string(), "/T"])
            .status();
    }
}

/// Kill the spawned tree. On Unix the leader is the process-group id
/// (we set `process_group(0)` at spawn). On Windows, `taskkill /T` walks
/// the tree. Missing processes are fine — this is a backstop.
pub fn kill_spawned_group(leader_pid: u32) {
    if leader_pid == 0 {
        return;
    }
    #[cfg(unix)]
    signal_group(leader_pid, libc::SIGKILL);
    #[cfg(windows)]
    {
        let _ = std::process::Command::new("taskkill")
            .args(["/PID", &leader_pid.to_string(), "/T", "/F"])
            .status();
    }
}

/// The process-group id `kill(2)` should get for `leader_pid`, negated.
/// `None` for 0 and 1: `kill(0)` is our own group and `kill(-1)` is every
/// process we may signal, so neither may ever be a daemon's group.
#[cfg(unix)]
fn group_target(leader_pid: u32) -> Option<libc::pid_t> {
    let pid = libc::pid_t::try_from(leader_pid).ok()?;
    (pid > 1).then_some(-pid)
}

/// Signal the whole group with the syscall, not `/usr/bin/kill`.
///
/// procps-ng 4.0.4 as shipped in Ubuntu 24.04 reads the first digit of
/// `kill -KILL -1234` as an option: `-9115` signalled group 9 (nothing,
/// so the daemon outlived quit) and `-1208` signalled -1, every process
/// the user owns. Ubuntu 26.04's procps is patched. A missing group is
/// fine; this is a backstop.
#[cfg(unix)]
fn signal_group(leader_pid: u32, signal: libc::c_int) {
    let Some(target) = group_target(leader_pid) else {
        return;
    };
    // SAFETY: kill(2) takes plain integers and touches no memory of ours.
    unsafe {
        libc::kill(target, signal);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    fn parents(pairs: &[(u32, u32)]) -> impl Fn(u32) -> Option<u32> + '_ {
        let map: HashMap<u32, u32> = pairs.iter().copied().collect();
        move |pid| map.get(&pid).copied()
    }

    #[test]
    fn exact_pid_matches() {
        assert!(pid_is_spawned_or_descendant(7, 7, |_| None));
    }

    #[test]
    fn zero_never_matches() {
        assert!(!pid_is_spawned_or_descendant(0, 7, |_| None));
        assert!(!pid_is_spawned_or_descendant(7, 0, |_| None));
    }

    #[test]
    fn direct_child_matches() {
        // bootloader 10, real daemon 11
        assert!(pid_is_spawned_or_descendant(10, 11, parents(&[(11, 10)])));
    }

    #[test]
    fn grandchild_matches() {
        assert!(pid_is_spawned_or_descendant(
            10,
            12,
            parents(&[(12, 11), (11, 10)]),
        ));
    }

    #[test]
    fn unrelated_pid_does_not_match() {
        assert!(!pid_is_spawned_or_descendant(
            10,
            99,
            parents(&[(99, 1), (11, 10)]),
        ));
    }

    #[test]
    fn missing_parent_refuses() {
        assert!(!pid_is_spawned_or_descendant(10, 11, |_| None));
    }

    #[test]
    fn cycle_refuses() {
        assert!(!pid_is_spawned_or_descendant(
            10,
            11,
            parents(&[(11, 12), (12, 11)]),
        ));
    }

    #[test]
    fn a_process_with_other_parents_is_unrelated() {
        let tree = parents(&[(99, 98), (98, 1), (1, 0), (11, 10)]);
        assert!(pid_is_unrelated(10, 99, &tree, |_| false));
    }

    #[test]
    fn our_own_daemon_is_never_unrelated() {
        let tree = parents(&[(12, 11), (11, 10), (10, 1), (1, 0)]);
        assert!(!pid_is_unrelated(10, 10, &tree, |_| false));
        assert!(!pid_is_unrelated(10, 11, &tree, |_| false));
        assert!(!pid_is_unrelated(10, 12, &tree, |_| false));
    }

    #[test]
    fn a_parent_that_cannot_be_read_proves_nothing() {
        // 12 is ours: 12 -> 11 -> 10, with one lookup failing.
        assert!(!pid_is_unrelated(10, 12, |_| None, |_| false));
        assert!(!pid_is_unrelated(10, 12, parents(&[(12, 11)]), |_| false));
        assert!(!pid_is_unrelated(10, 12, |_| None, |_| true));
    }

    #[test]
    fn a_parent_that_quit_ends_the_line() {
        // Windows: 98 started 99 and quit.
        assert!(pid_is_unrelated(10, 99, parents(&[(99, 98)]), |p| p == 98));
    }

    #[test]
    fn a_live_process_outside_our_tree_is_unrelated() {
        let mut other = std::process::Command::new(if cfg!(windows) { "ping" } else { "sleep" })
            .args(if cfg!(windows) {
                &["-n", "30", "127.0.0.1"][..]
            } else {
                &["30"][..]
            })
            .stdout(std::process::Stdio::null())
            .spawn()
            .unwrap();
        let me = std::process::id();
        let (theirs, ours) = (
            port_file_is_unrelated(other.id(), me),
            port_file_is_unrelated(me, other.id()),
        );
        let _ = other.kill();
        let _ = other.wait();
        assert!(theirs);
        assert!(!ours);
    }

    #[cfg(unix)]
    #[test]
    fn only_a_pid_nobody_has_is_certainly_gone() {
        let mut child = std::process::Command::new("sleep")
            .arg("30")
            .spawn()
            .unwrap();
        assert!(pid_may_be_alive(child.id()));
        let _ = child.kill();
        let _ = child.wait();
        assert!(!pid_may_be_alive(child.id()));
        // Process 1 is running, and most users may not signal it.
        assert!(pid_may_be_alive(1));
        assert!(!pid_may_be_alive(0));
    }

    #[cfg(unix)]
    #[test]
    fn group_target_never_names_our_group_or_everyone() {
        assert_eq!(group_target(0), None);
        assert_eq!(group_target(1), None);
        assert_eq!(group_target(u32::MAX), None);
        assert_eq!(group_target(1208), Some(-1208));
    }

    /// Ubuntu 24.04's `kill -TERM -1208` signalled every process the user
    /// owns, and `-9115` signalled group 9. Either way the neighbour
    /// group's fate gives it away.
    #[cfg(unix)]
    #[test]
    fn group_signals_reach_that_group_and_no_other() {
        use std::os::unix::process::{CommandExt, ExitStatusExt};
        use std::time::{Duration, Instant};

        let spawn = || {
            std::process::Command::new("sleep")
                .arg("30")
                .process_group(0)
                .spawn()
                .expect("sleep")
        };
        let reaped = |child: &mut std::process::Child| {
            let deadline = Instant::now() + Duration::from_secs(3);
            loop {
                if let Some(status) = child.try_wait().unwrap() {
                    return status.signal();
                }
                assert!(Instant::now() < deadline, "group was not signalled");
                std::thread::sleep(Duration::from_millis(20));
            }
        };
        let mut target = spawn();
        let mut neighbour = spawn();

        term_spawned_group(target.id());
        assert_eq!(reaped(&mut target), Some(libc::SIGTERM));
        assert!(
            neighbour.try_wait().unwrap().is_none(),
            "SIGTERM reached another group"
        );

        kill_spawned_group(neighbour.id());
        assert_eq!(reaped(&mut neighbour), Some(libc::SIGKILL));
    }

    /// A start asks for every process above the one in the port file, several
    /// times a second. One `ps` for each made that more than a second long.
    #[cfg(target_os = "linux")]
    #[test]
    fn a_parent_is_read_without_starting_a_program() {
        const AGAIN: &str = "TST_TEST_NO_PROGRAMS";
        if std::env::var_os(AGAIN).is_some() {
            let me = std::process::id();
            assert_eq!(parent_pid(me), Some(std::os::unix::process::parent_id()));
            assert_eq!(parent_pid(1), Some(0));
            assert_eq!(parent_pid(u32::MAX), None);
            return;
        }
        let name = "daemon::daemon_pid::tests::a_parent_is_read_without_starting_a_program";
        let run = std::process::Command::new(std::env::current_exe().unwrap())
            .args(["--exact", name])
            .env(AGAIN, "1")
            .env("PATH", "/no-programs-here")
            .output()
            .unwrap();
        let said = String::from_utf8_lossy(&run.stdout);
        assert!(run.status.success() && said.contains("1 passed"), "{said}");
    }

    #[test]
    fn live_self_is_descendant_of_its_parent() {
        let me = std::process::id();
        let Some(parent) = parent_pid(me) else {
            return;
        };
        assert!(pid_is_spawned_or_descendant(parent, me, parent_pid));
        assert!(!pid_is_spawned_or_descendant(me, parent, parent_pid));
        assert!(port_file_belongs_to_spawn(me, me));
        assert!(port_file_belongs_to_spawn(parent, me));
        assert!(pid_is_alive(me));
        assert!(!pid_is_alive(0));
    }
}
