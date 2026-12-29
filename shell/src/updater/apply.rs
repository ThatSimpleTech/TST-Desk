//! Replace the running install after the process exits.
//!
//! The helper is a fixed script. Paths arrive as arguments, never
//! interpolated, and it waits out the host so it is not copying over a
//! binary that is still mapped. A `target/` build is a dev tree: it can
//! report a release, and it must not install over itself.

use std::path::{Path, PathBuf};
use std::process::Stdio;

use tauri::utils::config::BundleType;

use super::plan::PackageKind;
use super::stage;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ApplyTarget {
    pub packaged: bool,
    pub can_apply: bool,
    pub can_open_installer: bool,
    pub dest: Option<PathBuf>,
}

pub fn looks_like_dev_build(exe: &Path) -> bool {
    exe.components().any(|c| c.as_os_str() == "target")
}

pub fn macos_bundle_from_exe(exe: &Path) -> Option<PathBuf> {
    let macos = exe.parent()?;
    if macos.file_name()? != "MacOS" {
        return None;
    }
    let contents = macos.parent()?;
    if contents.file_name()? != "Contents" {
        return None;
    }
    let app = contents.parent()?;
    if app.extension()? != "app" {
        return None;
    }
    Some(app.to_path_buf())
}

pub fn dir_writable(dir: &Path) -> bool {
    let probe = dir.join(".tst-update-probe");
    match std::fs::write(&probe, b"") {
        Ok(()) => {
            let _ = std::fs::remove_file(&probe);
            true
        }
        Err(_) => false,
    }
}

pub fn assess(kind: PackageKind, exe: &Path) -> ApplyTarget {
    if looks_like_dev_build(exe) {
        return ApplyTarget {
            packaged: false,
            can_apply: false,
            can_open_installer: false,
            dest: None,
        };
    }
    match kind {
        PackageKind::MacosDmg => match macos_bundle_from_exe(exe) {
            Some(bundle) => {
                let writable = bundle.parent().is_some_and(dir_writable);
                ApplyTarget {
                    packaged: true,
                    can_apply: writable,
                    can_open_installer: !writable,
                    dest: Some(bundle),
                }
            }
            None => unpackaged(),
        },
        PackageKind::AppImage => match std::env::var_os("APPIMAGE") {
            Some(raw) => {
                let dest = PathBuf::from(raw);
                let writable = dest.parent().is_some_and(dir_writable) && dest.is_file();
                ApplyTarget {
                    packaged: true,
                    can_apply: writable,
                    can_open_installer: !writable,
                    dest: Some(dest),
                }
            }
            None => ApplyTarget {
                packaged: true,
                can_apply: false,
                can_open_installer: true,
                dest: None,
            },
        },
        PackageKind::Msi | PackageKind::Nsis => ApplyTarget {
            packaged: true,
            can_apply: true,
            can_open_installer: false,
            dest: None,
        },
        PackageKind::Deb => ApplyTarget {
            packaged: true,
            can_apply: false,
            can_open_installer: true,
            dest: None,
        },
    }
}

fn unpackaged() -> ApplyTarget {
    ApplyTarget {
        packaged: false,
        can_apply: false,
        can_open_installer: false,
        dest: None,
    }
}

/// Whether this app was installed with `setup.exe` (NSIS). The bundler writes
/// into the program what it is packed in; an app without that mark is told by
/// the uninstaller, which only `setup.exe` puts beside it.
pub fn installed_by_setup(mark: Option<BundleType>, exe: &Path) -> bool {
    match mark {
        Some(mark) => mark == BundleType::Nsis,
        None => exe.with_file_name("uninstall.exe").is_file(),
    }
}

pub fn current_exe() -> Result<PathBuf, String> {
    std::env::current_exe().map_err(|e| format!("could not locate this app: {e}"))
}

pub fn file_sha256(path: &Path) -> Result<String, String> {
    let bytes = std::fs::read(path).map_err(|e| format!("could not read the download: {e}"))?;
    Ok(super::plan::sha256_hex(&bytes))
}

/// Copy `TST Desk.app` out of a disk image. The image itself was already
/// checksum-verified; this only unpacks it.
#[cfg(target_os = "macos")]
pub fn extract_macos_app(dmg: &Path, dest_dir: &Path) -> Result<PathBuf, String> {
    std::fs::create_dir_all(dest_dir).map_err(|e| format!("could not stage the update: {e}"))?;
    let mount = dest_dir.join("mnt");
    let _ = std::fs::remove_dir_all(&mount);
    std::fs::create_dir_all(&mount).map_err(|e| format!("could not stage the update: {e}"))?;
    let attach = std::process::Command::new("/usr/bin/hdiutil")
        .args(["attach", "-nobrowse", "-readonly", "-mountpoint"])
        .arg(&mount)
        .arg(dmg)
        .output()
        .map_err(|e| format!("couldn't open the disk image: {e}"))?;
    if !attach.status.success() {
        let _ = std::fs::remove_dir_all(&mount);
        let err = String::from_utf8_lossy(&attach.stderr);
        return Err(format!("couldn't open the disk image: {}", err.trim()));
    }
    let result = (|| {
        let app = mount.join("TST Desk.app");
        if !app.is_dir() {
            return Err("the disk image has no TST Desk.app".into());
        }
        let staged = dest_dir.join("TST Desk.app");
        let _ = std::fs::remove_dir_all(&staged);
        let copy = std::process::Command::new("/usr/bin/ditto")
            .arg(&app)
            .arg(&staged)
            .output()
            .map_err(|e| format!("couldn't copy the app out of the disk image: {e}"))?;
        if !copy.status.success() {
            let err = String::from_utf8_lossy(&copy.stderr);
            return Err(format!(
                "couldn't copy the app out of the disk image: {}",
                err.trim()
            ));
        }
        Ok(staged)
    })();
    let _ = std::process::Command::new("/usr/bin/hdiutil")
        .args(["detach", "-force"])
        .arg(&mount)
        .output();
    let _ = std::fs::remove_dir_all(&mount);
    result
}

#[cfg(not(target_os = "macos"))]
pub fn extract_macos_app(_dmg: &Path, _dest_dir: &Path) -> Result<PathBuf, String> {
    Err("disk images are only installed on macOS".into())
}

// Each helper opens the app again whatever becomes of the copy, and leaves a
// note for the next window when it failed (TD-5583, `stage::take_failure`).
// Before, a failed copy ended the helper: no app, and no word about it.

// The engine can outlive the app (TD-5603), so each waits for that process too.
// The app asked it to stop when it quit; one that is still there then was left
// by a crash, and it is asked once more before it is killed.

pub(super) const MACOS_HELPER: &str = r#"#!/bin/bash
# Args: pid, staged.app, dest.app, version, note, engine's pid or 0, then what
# the app is started with. Paths are arguments so nothing here is expanded.
set -uo pipefail
pid="$1"
src="$2"
dest="$3"
version="$4"
note="$5"
engine="${6:-0}"
if [ "$#" -gt 6 ]; then shift 6; else set --; fi
is_engine() {
  case "$(ps -ww -o args= -p "$engine" 2>/dev/null)" in
    *--parent-pid*) return 0 ;;
    *) return 1 ;;
  esac
}
ask_engine() {
  kill "$1" -- "-$engine" 2>/dev/null || kill "$1" "$engine" 2>/dev/null || true
}
failed() {
  echo "$1" >&2
  printf '%s\n%s\n' "$version" "$1" > "$note"
}
i=0
while [ "$i" -lt 120 ]; do
  if ! kill -0 "$pid" 2>/dev/null; then
    break
  fi
  i=$((i + 1))
  sleep 0.5
done
if kill -0 "$pid" 2>/dev/null; then
  failed "TST Desk did not quit"
  exit 1
fi
if [ "$engine" -gt 1 ]; then
  i=0
  while is_engine && [ "$i" -lt 40 ]; do
    if [ "$i" -eq 20 ]; then ask_engine -TERM; fi
    i=$((i + 1))
    sleep 0.5
  done
  if is_engine; then ask_engine -KILL; fi
fi
parent="$(dirname "$dest")"
base="$(basename "$dest")"
old="$parent/.$base.previous"
rm -rf "$old"
if why="$(mv "$dest" "$old" 2>&1)"; then
  if why="$(ditto "$src" "$dest" 2>&1)"; then
    xattr -dr com.apple.quarantine "$dest" 2>/dev/null || true
    rm -rf "$old"
  else
    failed "${why:-the app could not be copied}"
    # Half a copy: the old app would be moved into it.
    rm -rf "$dest"
    mv "$old" "$dest"
  fi
else
  failed "${why:-the old app could not be moved aside}"
fi
if [ "$#" -gt 0 ]; then
  open "$dest" --args "$@"
else
  open "$dest"
fi
"#;

pub(super) const APPIMAGE_HELPER: &str = r#"#!/bin/bash
set -euo pipefail
pid="$1"
src="$2"
dest="$3"
version="$4"
record="$5"
note="${6:-/dev/null}"
engine="${7:-0}"
if [ "$#" -gt 7 ]; then shift 7; else set --; fi
is_engine() {
  case "$(ps -ww -o args= -p "$engine" 2>/dev/null)" in
    *--parent-pid*) return 0 ;;
    *) return 1 ;;
  esac
}
ask_engine() {
  kill "$1" -- "-$engine" 2>/dev/null || kill "$1" "$engine" 2>/dev/null || true
}
failed() {
  echo "$1" >&2
  printf '%s\n%s\n' "$version" "$1" > "$note" || true
}
i=0
while [ "$i" -lt 120 ]; do
  if ! kill -0 "$pid" 2>/dev/null; then
    break
  fi
  i=$((i + 1))
  sleep 0.5
done
if kill -0 "$pid" 2>/dev/null; then
  failed "TST Desk did not quit"
  exit 1
fi
if [ "$engine" -gt 1 ]; then
  i=0
  while is_engine && [ "$i" -lt 40 ]; do
    if [ "$i" -eq 20 ]; then ask_engine -TERM; fi
    i=$((i + 1))
    sleep 0.5
  done
  if is_engine; then ask_engine -KILL; fi
fi
# Two windows can restart together with different downloads: one installer at
# a time, and an older version never replaces a newer one.
exec 9>>"$record"
flock 9 || true
newest="$(printf '%s\n' "$version" "$(cat "$record")" | sort -V | tail -n 1)"
if [ "$newest" = "$version" ]; then
  # An installer that was killed left its copy behind.
  for left in "$dest".tst-new.*; do
    owner="${left##*.}"
    case "$owner" in
      '' | *[!0-9]*) continue ;;
    esac
    [ -e "/proc/$owner" ] || rm -f "$left"
  done
  tmp="$dest.tst-new.$$"
  trap 'rm -f "$tmp"' EXIT
  if why="$( { cp -f "$src" "$tmp" && chmod +x "$tmp" && mv -f "$tmp" "$dest"; } 2>&1 )"; then
    printf '%s\n' "$version" > "$record" || true
  else
    failed "${why:-the new version could not be copied}"
  fi
fi
exec 9>&-
nohup "$dest" "$@" >/dev/null 2>&1 &
exit 0
"#;

/// For the `.msi` and for `setup.exe`. The path goes in quotes: msiexec got
/// `/i C:\Users\Jane Doe\...` as two arguments and refused it.
pub(super) const WINDOWS_HELPER: &str = r#"param(
  [Parameter(Mandatory = $true)][int]$WaitPid,
  [Parameter(Mandatory = $true)][string]$Installer,
  [Parameter(Mandatory = $true)][string]$App,
  [Parameter(Mandatory = $true)][string]$Version,
  [Parameter(Mandatory = $true)][string]$Note,
  [int]$EnginePid = 0,
  [switch]$Background,
  [switch]$KeepWorking
)
function Write-Failure([string]$Why) {
  Write-Output $Why
  Set-Content -LiteralPath $Note -Encoding UTF8 -Value @($Version, $Why)
}
$deadline = (Get-Date).AddMinutes(2)
while (Get-Process -Id $WaitPid -ErrorAction SilentlyContinue) {
  if ((Get-Date) -gt $deadline) {
    Write-Failure "TST Desk did not quit"
    exit 1
  }
  Start-Sleep -Milliseconds 500
}
if ($EnginePid -gt 0) {
  $deadline = (Get-Date).AddSeconds(20)
  while (Get-Process -Id $EnginePid -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq "tstd" }) {
    if ((Get-Date) -gt $deadline) {
      & "$env:SystemRoot\System32\taskkill.exe" /PID $EnginePid /T /F
      break
    }
    Start-Sleep -Milliseconds 500
  }
}
$code = 0
try {
  if ([System.IO.Path]::GetExtension($Installer) -eq ".msi") {
    $program = "$env:SystemRoot\System32\msiexec.exe"
    $options = @("/i", "`"$Installer`"", "/passive", "/norestart")
  } else {
    $program = $Installer
    $options = @("/P", "/UPDATE")
  }
  $proc = Start-Process -FilePath $program -ArgumentList $options -Wait -PassThru -ErrorAction Stop
  $code = $proc.ExitCode
  if ($code -ne 0 -and $code -ne 3010) {
    Write-Failure "the installer ended with code $code"
  }
} catch {
  $code = 1
  Write-Failure $_.Exception.Message
}
$candidates = @(
  $App,
  "$env:ProgramFiles\TST Desk\tst-desk.exe",
  "${env:ProgramFiles(x86)}\TST Desk\tst-desk.exe",
  "$env:LOCALAPPDATA\TST Desk\tst-desk.exe"
)
$again = @()
if ($Background) { $again += "--background" }
if ($KeepWorking) { $again += "--keep-working" }
foreach ($exe in $candidates) {
  if (Test-Path -LiteralPath $exe) {
    if ($again) {
      Start-Process -FilePath $exe -ArgumentList $again
    } else {
      Start-Process -FilePath $exe
    }
    break
  }
}
exit $code
"#;

/// [`WINDOWS_HELPER`] takes them as switches: PowerShell reads a value that
/// begins with a dash as a name.
pub(super) fn windows_switches(arguments: &[&str]) -> Vec<&'static str> {
    let switches = [
        (crate::background::ARGUMENT, "-Background"),
        (crate::background::KEEP_WORKING, "-KeepWorking"),
    ];
    let given = switches.iter().filter(|(name, _)| arguments.contains(name));
    given.map(|(_, switch)| *switch).collect()
}

fn write_script(dir: &Path, name: &str, body: &str) -> Result<PathBuf, String> {
    std::fs::create_dir_all(dir).map_err(|e| format!("could not write the updater: {e}"))?;
    let path = dir.join(name);
    std::fs::write(&path, body).map_err(|e| format!("could not write the updater: {e}"))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o700));
    }
    Ok(path)
}

fn helper_log(dir: &Path) -> Result<std::fs::File, String> {
    std::fs::create_dir_all(dir).map_err(|e| format!("could not write the updater log: {e}"))?;
    std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(dir.join("apply.log"))
        .map_err(|e| format!("could not write the updater log: {e}"))
}

/// Start the helper in its own process group so quitting this app does
/// not take the copy with it. Returns its process id. The script goes in
/// this window's *stage*: bash reads a script as it runs it, so a second
/// window must not rewrite the one a first is running.
///
/// *engine* is the engine's process, if this window has one, and *arguments*
/// are what the new version is started with ([`crate::background`], TD-5603).
#[allow(clippy::too_many_arguments)]
pub fn spawn_helper(
    kind: PackageKind,
    version: &str,
    updates_dir: &Path,
    stage: &Path,
    src: &Path,
    dest: Option<&Path>,
    engine: Option<u32>,
    arguments: &[&str],
) -> Result<u32, String> {
    let engine = engine.unwrap_or(0).to_string();
    let pid = std::process::id().to_string();
    let log = helper_log(updates_dir)?;
    let err = log
        .try_clone()
        .map_err(|e| format!("could not write the updater log: {e}"))?;
    match kind {
        PackageKind::MacosDmg | PackageKind::AppImage => {
            let dest = dest.ok_or_else(|| "this install has no path to replace".to_string())?;
            let (name, body) = if kind == PackageKind::MacosDmg {
                ("apply-macos.sh", MACOS_HELPER)
            } else {
                ("apply-appimage.sh", APPIMAGE_HELPER)
            };
            let script = write_script(stage, name, body)?;
            let mut cmd = std::process::Command::new("/bin/bash");
            cmd.arg(&script)
                .arg(&pid)
                .arg(src)
                .arg(dest)
                .arg(version)
                .stdin(Stdio::null())
                .stdout(log)
                .stderr(err);
            if kind == PackageKind::AppImage {
                cmd.arg(stage::opened_record(updates_dir, dest));
            }
            cmd.arg(stage::failure_note(updates_dir))
                .arg(&engine)
                .args(arguments);
            // TD-5427: the new version decides about compositing itself.
            crate::webview_watch::drop_own_variable(&mut cmd);
            #[cfg(unix)]
            {
                use std::os::unix::process::CommandExt;
                cmd.process_group(0);
            }
            cmd.spawn()
                .map(|child| child.id())
                .map_err(|e| format!("could not start the installer: {e}"))
        }
        PackageKind::Msi | PackageKind::Nsis => {
            let script = write_script(stage, "apply-windows.ps1", WINDOWS_HELPER)?;
            let mut cmd = std::process::Command::new("powershell");
            cmd.args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"])
                .arg(&script)
                .arg("-WaitPid")
                .arg(&pid)
                .arg("-Installer")
                .arg(src)
                .arg("-App")
                .arg(current_exe()?)
                .arg("-Version")
                .arg(version)
                .arg("-Note")
                .arg(stage::failure_note(updates_dir))
                .args(["-EnginePid", &engine])
                .args(windows_switches(arguments))
                .stdin(Stdio::null())
                .stdout(log)
                .stderr(err);
            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                const DETACHED: u32 = 0x0000_0008;
                const NEW_GROUP: u32 = 0x0000_0200;
                cmd.creation_flags(DETACHED | NEW_GROUP);
            }
            cmd.spawn()
                .map(|child| child.id())
                .map_err(|e| format!("could not start the installer: {e}"))
        }
        PackageKind::Deb => Err("a .deb opens in the system installer".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bundle_path_is_the_app_not_the_binary() {
        let exe = Path::new("/Applications/TST Desk.app/Contents/MacOS/tst-desk");
        let bundle = macos_bundle_from_exe(exe).unwrap();
        assert_eq!(bundle, Path::new("/Applications/TST Desk.app"));
        assert!(macos_bundle_from_exe(Path::new("/usr/local/bin/tst-desk")).is_none());
    }

    /// m-win-msi: the updater put the .msi beside an app from `setup.exe`.
    #[test]
    fn setup_exe_is_told_from_the_msi() {
        let dir = std::env::temp_dir().join(format!("tst-5583-setup-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let exe = dir.join("tst-desk.exe");
        assert!(!installed_by_setup(None, &exe));
        assert!(installed_by_setup(Some(BundleType::Nsis), &exe));
        std::fs::write(dir.join("uninstall.exe"), "").unwrap();
        assert!(installed_by_setup(None, &exe));
        assert!(!installed_by_setup(Some(BundleType::Msi), &exe));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_target_tree_is_not_an_install() {
        let exe = Path::new("/src/TST-Desk/shell/target/release/tst-desk");
        assert!(looks_like_dev_build(exe));
        let target = assess(PackageKind::MacosDmg, exe);
        assert!(!target.packaged);
        assert!(!target.can_apply);
        let installed = Path::new("/Applications/TST Desk.app/Contents/MacOS/tst-desk");
        assert!(!looks_like_dev_build(installed));
    }
}
