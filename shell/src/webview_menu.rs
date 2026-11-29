//! The engine's own menus and downloads, kept out of the app (TD-5409, PKGUI-01).
//!
//! WebKitGTK's link menu offered "Download Linked File": the webview fetched a
//! URL a reply chose and wrote it into the process's working folder with no
//! prompt, no progress and no record. "Open Link" did nothing. The window now
//! shows its own menu on a link (ui/src/lib/components/chat/LinkMenu.svelte);
//! this is the wall behind it on Linux:
//!
//! - every download a webview starts is cancelled, and logged without its URL;
//! - the engine's menu never offers to open or download a link, image, video
//!   or audio, and a text field's menu has no emoji picker, input-method or
//!   Unicode control-character submenus.

use tauri::plugin::{Builder, TauriPlugin};
use tauri::Runtime;

/// The engine menu actions the app never offers, by their WebKitGTK names.
pub const REMOVED: &[&str] = &[
    "OpenLink",
    "OpenLinkInNewWindow",
    "DownloadLinkToDisk",
    "OpenImageInNewWindow",
    "DownloadImageToDisk",
    "OpenFrameInNewWindow",
    "OpenVideoInNewWindow",
    "OpenAudioInNewWindow",
    "DownloadVideoToDisk",
    "DownloadAudioToDisk",
    "InsertEmoji",
    "Unicode",
    "InputMethods",
];

pub fn plugin<R: Runtime>() -> TauriPlugin<R> {
    Builder::new("webview-menu")
        .on_webview_ready(|webview| {
            #[cfg(target_os = "linux")]
            linux::guard(&webview);
            #[cfg(not(target_os = "linux"))]
            let _ = webview;
        })
        .build()
}

#[cfg(target_os = "linux")]
mod linux {
    use std::sync::atomic::{AtomicBool, Ordering};

    use webkit2gtk::{
        ContextMenuAction, ContextMenuExt, ContextMenuItemExt, DownloadExt, WebContextExt,
        WebViewExt,
    };

    use super::REMOVED;

    /// The webviews share one context: its download handler is connected once.
    static DOWNLOADS_GUARDED: AtomicBool = AtomicBool::new(false);

    fn removed(action: ContextMenuAction) -> bool {
        REMOVED.contains(&format!("{action:?}").as_str())
    }

    pub fn guard<R: tauri::Runtime>(webview: &tauri::Webview<R>) {
        let _ = webview.with_webview(|platform| {
            let view = platform.inner();
            if let Some(context) = view.context() {
                if !DOWNLOADS_GUARDED.swap(true, Ordering::SeqCst) {
                    context.connect_download_started(|_, download| {
                        // No save flow exists, so nothing is fetched to disk.
                        download.cancel();
                        log::warn!("cancelled a download the webview started");
                    });
                }
            }
            view.connect_context_menu(|_, menu, _event, _hit| {
                for item in menu.items() {
                    if removed(item.stock_action()) {
                        menu.remove(&item);
                    }
                }
                false // show what is left
            });
        });
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        #[test]
        fn the_engines_link_and_download_actions_are_named_as_webkitgtk_names_them() {
            for action in [
                ContextMenuAction::OpenLink,
                ContextMenuAction::DownloadLinkToDisk,
                ContextMenuAction::InsertEmoji,
                ContextMenuAction::Unicode,
            ] {
                assert!(removed(action), "{action:?}");
            }
            for kept in [
                ContextMenuAction::Copy,
                ContextMenuAction::Cut,
                ContextMenuAction::Paste,
                ContextMenuAction::SelectAll,
                ContextMenuAction::CopyLinkToClipboard,
            ] {
                assert!(!removed(kept), "{kept:?}");
            }
        }
    }
}
