//! Remembers what the web process printed before it died (TD-5427).
//!
//! WebKitGTK starts its web process itself and the child inherits the host's
//! stderr, so the only way to read its last words is to stand between that
//! stderr and where it went. A small forked process does the copying: it
//! passes every byte on unchanged and hands the host a second copy. It is a
//! process rather than a thread so that nothing printed is lost, and no
//! writer gets a broken pipe, if the host itself aborts or exits first.

use std::io::{BufRead, BufReader};
use std::os::fd::{FromRawFd, RawFd};
use std::sync::atomic::{AtomicI32, Ordering};
use std::sync::Mutex;

/// The stderr this process was started with, while the relay stands.
static ORIGINAL: AtomicI32 = AtomicI32::new(-1);
static LAST: Mutex<Option<(u8, String)>> = Mutex::new(None);

/// How much a line says about a view that cannot draw.
fn rank(line: &str) -> u8 {
    let lower = line.to_ascii_lowercase();
    let graphics = lower.contains("egl") || lower.contains("gbm");
    // Mesa follows a failure with lines that only list devices; skip those.
    let failure = ["error", "fail", "could not"]
        .iter()
        .any(|w| lower.contains(w));
    if line.contains("Aborting") {
        2
    } else {
        u8::from(graphics && failure)
    }
}

/// Keep the newest line of the highest rank seen.
fn remember(slot: &mut Option<(u8, String)>, line: &str) {
    let line = line.trim();
    let found = rank(line);
    if found > 0 && slot.as_ref().map_or(true, |(kept, _)| found >= *kept) {
        *slot = Some((found, line.to_string()));
    }
}

/// The web process's last graphics error, if it printed one.
pub fn last_line() -> Option<String> {
    let slot = LAST.lock().unwrap_or_else(|e| e.into_inner());
    slot.as_ref().map(|(_, line)| line.clone())
}

fn pipe() -> Option<(RawFd, RawFd)> {
    let mut fds = [0; 2];
    // SAFETY: pipe2 writes two descriptors into the array it is given.
    (unsafe { libc::pipe2(fds.as_mut_ptr(), libc::O_CLOEXEC) } == 0).then(|| (fds[0], fds[1]))
}

/// The forked copier. Only async-signal-safe calls: read, write, _exit.
///
/// # Safety
/// Must run in the child of a fork, and never returns.
unsafe fn copy_until_closed(from: RawFd, original: RawFd, tap: RawFd) -> ! {
    let mut buf = [0u8; 4096];
    loop {
        let read = libc::read(from, buf.as_mut_ptr().cast(), buf.len());
        if read < 0 && std::io::Error::last_os_error().kind() == std::io::ErrorKind::Interrupted {
            continue;
        }
        if read <= 0 {
            // Every writer is gone.
            libc::_exit(0);
        }
        let mut sent = 0;
        while sent < read as usize {
            let n = libc::write(original, buf[sent..].as_ptr().cast(), read as usize - sent);
            if n <= 0 {
                break;
            }
            sent += n as usize;
        }
        // Non-blocking: a host that stopped reading must not stall stderr.
        libc::write(tap, buf.as_ptr().cast(), read as usize);
    }
}

/// Put the relay in place. Call before any thread and any web view starts.
/// If it cannot be set up, stderr stays as it was and no line is captured.
pub fn install() {
    let Some((data_read, data_write)) = pipe() else {
        return;
    };
    let Some((tap_read, tap_write)) = pipe() else {
        return;
    };
    // SAFETY: plain descriptor calls; the fork happens while this process has
    // one thread, and the child only reads, writes and exits.
    unsafe {
        let original = libc::fcntl(libc::STDERR_FILENO, libc::F_DUPFD_CLOEXEC, 3);
        if original < 0 {
            return;
        }
        libc::fcntl(tap_write, libc::F_SETFL, libc::O_NONBLOCK);
        // Forked twice, so the copier is not this process's child and no
        // zombie is left when it ends.
        match libc::fork() {
            -1 => return,
            0 => {
                libc::close(data_write);
                libc::close(tap_read);
                match libc::fork() {
                    0 => copy_until_closed(data_read, original, tap_write),
                    pid => libc::_exit(i32::from(pid < 0)),
                }
            }
            first => {
                let mut status = 0;
                while libc::waitpid(first, &mut status, 0) < 0
                    && std::io::Error::last_os_error().kind() == std::io::ErrorKind::Interrupted
                {
                }
                if status != 0 {
                    return;
                }
            }
        }
        libc::close(data_read);
        libc::close(tap_write);
        // dup2 leaves fd 2 open across exec, so children write to the relay.
        if libc::dup2(data_write, libc::STDERR_FILENO) >= 0 {
            ORIGINAL.store(original, Ordering::SeqCst);
        }
        libc::close(data_write);
    }
    // SAFETY: tap_read is an open descriptor that nothing else owns.
    let tap = unsafe { std::fs::File::from_raw_fd(tap_read) };
    std::thread::spawn(move || {
        for line in BufReader::new(tap).split(b'\n').map_while(Result::ok) {
            let mut slot = LAST.lock().unwrap_or_else(|e| e.into_inner());
            remember(&mut slot, &String::from_utf8_lossy(&line));
        }
    });
}

/// Point stderr back where it was, so a relaunched process starts clean.
pub fn restore() {
    let original = ORIGINAL.swap(-1, Ordering::SeqCst);
    if original >= 0 {
        // SAFETY: `original` is the descriptor `install` duplicated.
        unsafe { libc::dup2(original, libc::STDERR_FILENO) };
    }
}

#[cfg(test)]
mod tests {
    use super::remember;

    const ABORT: &str = "Could not create default EGL display: EGL_BAD_PARAMETER. Aborting...";

    fn kept(lines: &[&str]) -> Option<String> {
        let mut slot = None;
        for line in lines {
            remember(&mut slot, line);
        }
        slot.map(|(_, line)| line)
    }

    #[test]
    fn the_abort_line_outlasts_later_graphics_warnings() {
        let lines = ["unrelated", ABORT, "libEGL warning: DRI3 error", "other"];
        assert_eq!(kept(&lines).as_deref(), Some(ABORT));
    }

    #[test]
    fn the_newest_graphics_failure_is_kept_without_an_abort() {
        let lines = [
            "libEGL warning: DRI3 error: Could not get DRI3 device",
            "libEGL warning: egl: failed to create dri2 screen",
            "libEGL warning: pci id for fd 20: 10de:2204, driver (null)",
            "a library failed to load",
        ];
        assert_eq!(
            kept(&lines).as_deref(),
            Some("libEGL warning: egl: failed to create dri2 screen")
        );
        assert_eq!(kept(&["noise"]), None);
    }
}
