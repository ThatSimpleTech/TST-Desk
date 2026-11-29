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
//!   Unicode control-character submenus;
//! - a text field's menu starts with Undo and Redo, which act on the
//!   window's own field history like the Edit menu's (TD-5407).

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
    use std::cell::RefCell;

    use tauri::{Emitter, Manager};
    use webkit2gtk::gio::SimpleAction;
    use webkit2gtk::{
        ContextMenuAction, ContextMenuExt, ContextMenuItem, ContextMenuItemExt, DownloadExt,
        HitTestResultExt, WebContext, WebContextExt, WebViewExt,
    };

    use super::REMOVED;
    use crate::edit_menu;

    thread_local! {
        /// The contexts whose downloads are already guarded. Webviews share
        /// one per data folder; a window with its own gets its own handler
        /// (review of TD-5409). GTK runs these on its main thread.
        static GUARDED: RefCell<Vec<WebContext>> = const { RefCell::new(Vec::new()) };
    }

    fn removed(action: ContextMenuAction) -> bool {
        REMOVED.contains(&format!("{action:?}").as_str())
    }

    fn guard_downloads(context: WebContext) {
        let fresh = GUARDED.with(|seen| {
            let mut seen = seen.borrow_mut();
            if seen.contains(&context) {
                return false;
            }
            seen.push(context.clone());
            true
        });
        if fresh {
            context.connect_download_started(|_, download| {
                // No save flow exists, so nothing is fetched to disk.
                download.cancel();
                log::warn!("cancelled a download the webview started");
            });
        }
    }

    /// An item that sends *command* to the windows, as the Edit menu does.
    fn edit_item<R: tauri::Runtime>(
        app: &tauri::AppHandle<R>,
        command: &'static str,
        label: &str,
    ) -> ContextMenuItem {
        let action = SimpleAction::new(command, None);
        let app = app.clone();
        action.connect_activate(move |_, _| {
            let _ = app.emit(edit_menu::EVENT, command);
        });
        ContextMenuItem::from_gaction(&action, label, None)
    }

    pub fn guard<R: tauri::Runtime>(webview: &tauri::Webview<R>) {
        let app = webview.app_handle().clone();
        let _ = webview.with_webview(move |platform| {
            let view = platform.inner();
            if let Some(context) = view.context() {
                guard_downloads(context);
            }
            view.connect_context_menu(move |_, menu, _event, hit| {
                for item in menu.items() {
                    if removed(item.stock_action()) {
                        menu.remove(&item);
                    }
                }
                if hit.context_is_editable() {
                    menu.prepend(&ContextMenuItem::new_separator());
                    menu.prepend(&edit_item(&app, "redo", "Redo"));
                    menu.prepend(&edit_item(&app, "undo", "Undo"));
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
