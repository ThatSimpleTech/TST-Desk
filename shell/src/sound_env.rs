//! The AppImage's own list of sound plug-ins (TD-5509).
//!
//! GStreamer caches the plug-ins it finds in one file per user. The AppImage
//! carries its own GStreamer with only the few it needs, from a folder whose
//! name changes at every start, so sharing that file would make every other
//! program on the computer look through its plug-ins again.

use std::ffi::OsString;
use std::path::PathBuf;

const REGISTRY_VAR: &str = "GST_REGISTRY_1_0";

/// Where the list goes, or None outside an AppImage or when one is chosen.
fn registry(var: impl Fn(&str) -> Option<OsString>) -> Option<PathBuf> {
    var("APPDIR")?;
    if var(REGISTRY_VAR).is_some() {
        return None;
    }
    let cache = var("XDG_CACHE_HOME")
        .map(PathBuf::from)
        .filter(|dir| dir.is_absolute())
        .or_else(|| Some(PathBuf::from(var("HOME")?).join(".cache")))?;
    Some(cache.join("tst-desk").join("gstreamer.bin"))
}

/// Call before any thread and any web view exists; the web view inherits it.
pub fn before_start() {
    if let Some(path) = registry(|name| std::env::var_os(name)) {
        std::env::set_var(REGISTRY_VAR, path);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn with(vars: &[(&str, &str)]) -> Option<PathBuf> {
        registry(|name| vars.iter().find(|(n, _)| *n == name).map(|(_, v)| v.into()))
    }

    #[test]
    fn an_appimage_keeps_its_own_list() {
        let home = ("HOME", "/home/me");
        let image = ("APPDIR", "/tmp/.mount_x");
        assert_eq!(
            with(&[home, image]),
            Some("/home/me/.cache/tst-desk/gstreamer.bin".into())
        );
        assert_eq!(
            with(&[home, image, ("XDG_CACHE_HOME", "/c")]),
            Some("/c/tst-desk/gstreamer.bin".into())
        );
    }

    #[test]
    fn everything_else_is_left_alone() {
        assert_eq!(with(&[("HOME", "/home/me")]), None);
        let chosen = [("HOME", "/h"), ("APPDIR", "/a"), (REGISTRY_VAR, "/mine")];
        assert_eq!(with(&chosen), None);
    }
}
