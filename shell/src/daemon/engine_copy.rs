//! Windows: the engine runs from a copy (TD-5603).
//!
//! Windows doesn't replace a program that is running. An engine can outlive
//! the app, so an installer that is started by hand would fail at `tstd.exe`.
//! The engine is started from `{data_dir}\engine\{version}\` instead. The
//! other systems replace the file and leave the running engine its own.

use std::path::{Path, PathBuf};

/// What the engine looks for in its own folder.
const BESIDE: [&str; 1] = ["agent-desktop.exe"];

/// The copy of *bundled* to start, made now if there is none yet. *bundled*
/// itself when it can't be copied. The copies of other versions go.
pub(super) fn place(bundled: &Path, data_dir: &Path, version: &str) -> PathBuf {
    let copies = data_dir.join("engine");
    match copy(bundled, &copies.join(version)) {
        Ok(engine) => {
            sweep(&copies, version, engine.file_name().unwrap_or_default());
            engine
        }
        Err(e) => {
            log::warn!("the engine could not be copied ({e}); starting it where it is");
            bundled.to_path_buf()
        }
    }
}

fn copy(bundled: &Path, folder: &Path) -> std::io::Result<PathBuf> {
    let name = bundled.file_name().ok_or(std::io::ErrorKind::NotFound)?;
    std::fs::create_dir_all(folder)?;
    for beside in BESIDE {
        let source = bundled.with_file_name(beside);
        if source.is_file() {
            copy_file(&source, &folder.join(beside))?;
        }
    }
    let engine = folder.join(name);
    copy_file(bundled, &engine)?;
    Ok(engine)
}

/// Nothing to do when the copy has the same size and date.
fn copy_file(source: &Path, copy: &Path) -> std::io::Result<()> {
    let from = source.metadata()?;
    let same = |to: std::fs::Metadata| {
        to.len() == from.len() && to.modified().ok() == from.modified().ok()
    };
    if copy.metadata().is_ok_and(same) {
        return Ok(());
    }
    // Under another name first: a copy cut in half must not be started.
    let half = copy.with_extension(format!("{}.new", std::process::id()));
    let copied = std::fs::copy(source, &half)
        .and_then(|_| std::fs::File::options().write(true).open(&half))
        .and_then(|file| file.set_modified(from.modified()?))
        .and_then(|()| std::fs::rename(&half, copy));
    if copied.is_err() {
        let _ = std::fs::remove_file(&half);
    }
    copied
}

/// The program goes first: while it runs, Windows refuses, and the rest of
/// that folder stays too.
fn sweep(copies: &Path, version: &str, engine: &std::ffi::OsStr) {
    let Ok(folders) = std::fs::read_dir(copies) else {
        return;
    };
    for folder in folders.flatten().filter(|f| f.file_name() != version) {
        let program = folder.path().join(engine);
        if !program.exists() || std::fs::remove_file(&program).is_ok() {
            let _ = std::fs::remove_dir_all(folder.path());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn folder(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("tst-5603-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("app")).unwrap();
        dir
    }

    #[test]
    fn the_engine_runs_from_a_copy_of_its_own_version() {
        let dir = folder("copy");
        let bundled = dir.join("app").join("tstd.exe");
        std::fs::write(&bundled, "one").unwrap();
        std::fs::write(dir.join("app").join("agent-desktop.exe"), "hands").unwrap();
        let first = place(&bundled, &dir, "0.5.20");
        assert_eq!(first, dir.join("engine/0.5.20/tstd.exe"));
        assert_eq!(std::fs::read_to_string(&first).unwrap(), "one");
        assert!(first.with_file_name("agent-desktop.exe").is_file());

        // Not copied again, and copied when the app's file is another one.
        let mark = |path: &Path| path.metadata().unwrap().modified().unwrap();
        assert_eq!(mark(&first), mark(&bundled));
        std::fs::write(&bundled, "two, and longer").unwrap();
        assert_eq!(place(&bundled, &dir, "0.5.20"), first);
        assert_eq!(std::fs::read_to_string(&first).unwrap(), "two, and longer");

        // The next version, and nothing is left of this one.
        let next = place(&bundled, &dir, "0.5.21");
        assert!(next.is_file());
        assert!(!dir.join("engine/0.5.20").exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn an_engine_that_cannot_be_copied_is_started_where_it_is() {
        let dir = folder("no-copy");
        let bundled = dir.join("app").join("tstd.exe");
        std::fs::write(&bundled, "one").unwrap();
        std::fs::write(dir.join("engine"), "not a folder").unwrap();
        assert_eq!(place(&bundled, &dir, "0.5.20"), bundled);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
