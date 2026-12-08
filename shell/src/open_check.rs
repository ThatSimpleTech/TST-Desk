//! What the window may hand to the OS opener (PKG-12, INSPECT-03).
//!
//! Every "open in the system editor" control goes through the host's
//! `open_path` command. The opener plugin's `allow-open-path` permission was
//! granted with no scope, which allows nothing, so every one of them did
//! nothing in a release build. Rather than a static glob scope (the paths sit
//! in whichever workspace the person picked), the host checks each path when
//! it is asked: it must exist, and it must not be something the OS opener
//! would run instead of show.

use std::path::{Path, PathBuf};

/// Binary installers and OS launchers that should not be launched blindly.
/// Source code and scripts (`.js`, `.sh`, `.py`, `.ps1`, etc.) open normally in
/// the user's editor.
const RUNNABLE: &[&str] = &[
    "desktop", "app", "appimage", "bin", "exe", "com", "msi", "msp", "scr", "lnk", "url", "deb",
    "rpm", "pkg", "dmg", "apk", "reg",
];

/// The canonical path to open, or why it is refused (a sentence for a toast).
pub fn openable(path: &str) -> Result<PathBuf, String> {
    let raw = Path::new(path.trim());
    if raw.as_os_str().is_empty() {
        return Err("No file was named.".into());
    }
    let real = raw
        .canonicalize()
        .map_err(|_| format!("{} is not there any more.", raw.display()))?;
    if real.is_dir() {
        return Ok(real);
    }
    let name = real
        .file_name()
        .map(|n| n.to_string_lossy().to_lowercase())
        .unwrap_or_default();
    let runnable_ext = real
        .extension()
        .map(|e| e.to_string_lossy().to_lowercase())
        .is_some_and(|e| RUNNABLE.contains(&e.as_str()));
    if runnable_ext || native_binary(&real) {
        return Err(format!(
            "{name} is a program or launcher, so it is not opened from here. Open its folder instead."
        ));
    }
    Ok(real)
}

/// True only for compiled native executables (ELF, Mach-O, or PE magic bytes).
/// Plain text scripts with `+x` (or files on exFAT/NTFS/WSL mounts where every
/// file carries `0755`) open normally in the user's editor.
fn native_binary(path: &Path) -> bool {
    use std::io::Read;
    let Ok(mut file) = std::fs::File::open(path) else {
        return false;
    };
    let mut magic = [0u8; 4];
    let Ok(n) = file.read(&mut magic) else {
        return false;
    };
    if n < 4 {
        return false;
    }
    matches!(
        magic,
        [0x7f, b'E', b'L', b'F'] // ELF
            | [0xfe, 0xed, 0xfa, 0xce] // Mach-O 32-bit BE
            | [0xce, 0xfa, 0xed, 0xfe] // Mach-O 32-bit LE
            | [0xfe, 0xed, 0xfa, 0xcf] // Mach-O 64-bit BE
            | [0xcf, 0xfa, 0xed, 0xfe] // Mach-O 64-bit LE
            | [0xca, 0xfe, 0xba, 0xbe] // Mach-O fat binary
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn scratch(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("tst-open-check-{}-{name}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn a_document_script_and_folder_open() {
        let dir = scratch("docs");
        for name in ["AGENTS.md", "index.js", "setup.sh", "script.py", "run.ps1"] {
            let file = dir.join(name);
            fs::write(&file, "# text\n").unwrap();
            assert_eq!(
                openable(file.to_str().unwrap()).unwrap(),
                file.canonicalize().unwrap(),
                "{name}"
            );
        }
        assert!(openable(dir.to_str().unwrap()).is_ok());
    }

    #[test]
    fn a_missing_path_is_refused_with_a_sentence() {
        let err = openable("/nonexistent/tst/nowhere.md").unwrap_err();
        assert!(err.contains("is not there any more"), "{err}");
        assert!(openable("  ").is_err());
    }

    #[test]
    fn binary_installers_and_launchers_are_refused() {
        let dir = scratch("run");
        for name in ["evil.desktop", "Install.EXE", "pkg.msi", "x.appimage", "app.dmg"] {
            let file = dir.join(name);
            fs::write(&file, "x").unwrap();
            let err = openable(file.to_str().unwrap()).unwrap_err();
            assert!(err.contains("program or launcher"), "{name}: {err}");
        }
    }

    #[cfg(unix)]
    #[test]
    fn executable_text_script_opens_while_elf_binary_is_refused() {
        use std::os::unix::fs::PermissionsExt;
        let dir = scratch("exec");
        let script = dir.join("notes.sh");
        fs::write(&script, "#!/bin/sh\necho hi\n").unwrap();
        fs::set_permissions(&script, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(openable(script.to_str().unwrap()).is_ok());

        let elf = dir.join("compiled_bin");
        fs::write(&elf, b"\x7fELF\x02\x01\x01\x00").unwrap();
        fs::set_permissions(&elf, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(openable(elf.to_str().unwrap()).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn a_link_is_judged_by_what_it_points_to() {
        let dir = scratch("link");
        let target = dir.join("launch.desktop");
        fs::write(&target, "[Desktop Entry]\n").unwrap();
        let link = dir.join("readme.md");
        std::os::unix::fs::symlink(&target, &link).unwrap();
        assert!(openable(link.to_str().unwrap()).is_err());
    }
}
