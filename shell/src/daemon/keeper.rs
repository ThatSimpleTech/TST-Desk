//! Which window looks after an engine that outlives its window (TD-5603).
//!
//! An engine started with `--outlive` goes on when its window crashed. The
//! next window finds it and takes over: it watches it, asks before a quit and
//! stops it. While the first window lives, a second one leaves it alone as
//! before (TD-5583). A lock on `{data_dir}/window.lock` tells the two apart:
//! the system drops it with the process that holds it, however that ends, and
//! no process number is compared.

use std::fs::File;
use std::path::Path;
use std::time::Duration;

/// How often a window looks whether the one that has the engine is gone.
const LOOK_EVERY: Duration = Duration::from_secs(2);
/// So often in a row it must be free. A window that has just started its
/// engine takes it a moment later ([`Keeper::insist`]).
const FREE_LOOKS: u32 = 3;

/// Held for as long as this window looks after the engine.
#[derive(Debug)]
pub(super) struct Keeper {
    /// `None` where the folder can't be locked: then nobody can hold it.
    _lock: Option<File>,
}

impl Keeper {
    /// `None` while another window holds it.
    pub(super) fn take(data_dir: &Path) -> Option<Self> {
        match lock(&data_dir.join("window.lock")) {
            Ok(file) => Some(Self { _lock: Some(file) }),
            Err(e) if held_by_another(&e) => None,
            Err(e) => {
                log::warn!("window.lock can't be locked ({e}); going on without it");
                Some(Self { _lock: None })
            }
        }
    }

    /// For a window with another one's engine: resolves once that window is
    /// gone.
    pub(super) async fn inherit(data_dir: &Path) -> Self {
        let mut free = 0;
        loop {
            tokio::time::sleep(LOOK_EVERY).await;
            match Self::take(data_dir) {
                Some(keeper) if free + 1 == FREE_LOOKS => return keeper,
                Some(_) => free += 1,
                None => free = 0,
            }
        }
    }

    /// For the window that started the engine: resolves once the one before
    /// has let go.
    pub(super) async fn insist(data_dir: &Path) -> Self {
        loop {
            tokio::time::sleep(LOOK_EVERY / 8).await;
            if let Some(keeper) = Self::take(data_dir) {
                return keeper;
            }
        }
    }
}

#[cfg(unix)]
fn lock(path: &Path) -> std::io::Result<File> {
    use std::os::fd::AsRawFd;
    // Closed on exec, so the engine does not inherit the lock.
    let file = File::options()
        .create(true)
        .truncate(false)
        .write(true)
        .open(path)?;
    // SAFETY: flock takes a descriptor that `file` keeps open.
    if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0 {
        Ok(file)
    } else {
        Err(std::io::Error::last_os_error())
    }
}

/// Opened for this process alone: a second open fails while it is held.
#[cfg(windows)]
fn lock(path: &Path) -> std::io::Result<File> {
    use std::os::windows::fs::OpenOptionsExt;
    File::options()
        .create(true)
        .truncate(false)
        .write(true)
        .share_mode(0)
        .open(path)
}

fn held_by_another(e: &std::io::Error) -> bool {
    const SHARING_VIOLATION: i32 = 32;
    if cfg!(windows) {
        e.raw_os_error() == Some(SHARING_VIOLATION)
    } else {
        e.kind() == std::io::ErrorKind::WouldBlock
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn one_window_at_a_time_and_the_next_when_it_is_gone() {
        let dir = std::env::temp_dir().join(format!("tst-5603-keeper-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let first = Keeper::take(&dir).expect("nobody has it");
        assert!(Keeper::take(&dir).is_none());
        drop(first);
        // A process that another test starts just now holds a copy of the open
        // file until it runs its program.
        let next = (0..100).find_map(|_| {
            std::thread::sleep(Duration::from_millis(20));
            Keeper::take(&dir)
        });
        assert!(next.is_some());
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// A folder that can't be locked must not leave the engine without a
    /// window that stops it.
    #[test]
    fn a_folder_that_cannot_be_locked_counts_as_free() {
        let nowhere = Path::new("/nonexistent/tst-5603");
        assert!(Keeper::take(nowhere).is_some());
    }
}
