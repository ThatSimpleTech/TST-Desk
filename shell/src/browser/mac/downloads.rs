//! Downloads: a link that downloads saves to the Downloads folder, and the
//! tab lists what it saved.

use std::cell::RefCell;
use std::collections::HashMap;
use std::path::{Path, PathBuf};

use objc2::rc::Retained;
use objc2::Message;
use objc2_web_kit::WKDownload;

use super::{emit_tab, TABS};

/// How many finished downloads a tab lists.
const DOWNLOADS_KEPT: usize = 20;

/// A download under way: its tab, and where it is being saved.
struct Download {
    tab: String,
    path: Option<PathBuf>,
    _download: Retained<WKDownload>,
}

thread_local! {
    static DOWNLOADS: RefCell<HashMap<usize, Download>> = RefCell::new(HashMap::new());
}

fn key(download: &WKDownload) -> usize {
    download as *const WKDownload as usize
}

/// A delegate's word that a load became a download.
pub(crate) fn download_started(tab: &str, download: &WKDownload) {
    DOWNLOADS.with(|d| {
        d.borrow_mut().insert(
            key(download),
            Download {
                tab: tab.to_string(),
                path: None,
                _download: download.retain(),
            },
        )
    });
}

/// Where a download is saved: the Downloads folder, under the name the
/// site suggests, numbered if that name is taken.
pub(crate) fn download_path(download: &WKDownload, suggested: &str) -> PathBuf {
    let folder = dirs::download_dir()
        .or_else(|| dirs::home_dir().map(|h| h.join("Downloads")))
        .unwrap_or_else(std::env::temp_dir);
    let _ = std::fs::create_dir_all(&folder);
    let path = free_name(&folder, suggested);
    DOWNLOADS.with(|d| {
        if let Some(entry) = d.borrow_mut().get_mut(&key(download)) {
            entry.path = Some(path.clone());
        }
    });
    path
}

/// A delegate's word that a download ended.
pub(crate) fn download_ended(download: &WKDownload, saved: bool) {
    let Some(done) = DOWNLOADS.with(|d| d.borrow_mut().remove(&key(download))) else {
        return;
    };
    let (true, Some(path)) = (saved, done.path) else {
        return;
    };
    TABS.with(|t| {
        if let Some(entry) = t.borrow_mut().get_mut(&done.tab) {
            entry.downloads.push(path.to_string_lossy().into_owned());
            let extra = entry.downloads.len().saturating_sub(DOWNLOADS_KEPT);
            entry.downloads.drain(..extra);
        }
    });
    emit_tab(&done.tab, false, None);
}

/// *suggested* in *folder*, or "name (2).ext" and up when it is taken. Only
/// the last part of the suggestion is used, so a site cannot name a path.
fn free_name(folder: &Path, suggested: &str) -> PathBuf {
    let name = Path::new(suggested)
        .file_name()
        .and_then(|n| n.to_str())
        .filter(|n| !n.is_empty() && *n != "." && *n != "..")
        .unwrap_or("download");
    let first = folder.join(name);
    if !first.exists() {
        return first;
    }
    let (stem, ext) = match name.rsplit_once('.') {
        Some((stem, ext)) if !stem.is_empty() => (stem, format!(".{ext}")),
        _ => (name, String::new()),
    };
    (2..10_000)
        .map(|n| folder.join(format!("{stem} ({n}){ext}")))
        .find(|p| !p.exists())
        .unwrap_or(first)
}

#[cfg(test)]
mod tests {
    use super::free_name;

    #[test]
    fn downloads_get_a_free_name_in_the_folder() {
        let dir = std::env::temp_dir().join(format!("tstdl-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        assert_eq!(free_name(&dir, "report.pdf"), dir.join("report.pdf"));
        std::fs::write(dir.join("report.pdf"), b"x").unwrap();
        assert_eq!(free_name(&dir, "report.pdf"), dir.join("report (2).pdf"));
        assert_eq!(free_name(&dir, "../../etc/passwd"), dir.join("passwd"));
        assert_eq!(free_name(&dir, ""), dir.join("download"));
        std::fs::write(dir.join("notes"), b"x").unwrap();
        assert_eq!(free_name(&dir, "notes"), dir.join("notes (2)"));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
