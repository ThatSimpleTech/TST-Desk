//! Where a tab sits: over a window's Browser pane, or in the holding window.
//!
//! The holding window is 1×1, invisible and click-through, and keeps its
//! pages drawing. A page in a hidden window, or one other windows cover,
//! stops drawing and a 3D page then screenshots blank (measured), so a tab is
//! never left in a window that is not on screen.

use objc2::rc::Retained;
use objc2::{MainThreadMarker, MainThreadOnly};
use objc2_app_kit::{
    NSBackingStoreType, NSColor, NSView, NSWindow, NSWindowCollectionBehavior, NSWindowStyleMask,
};
use objc2_foundation::{NSPoint, NSRect, NSSize};
use objc2_web_kit::WKWebView;

use super::{emit_tab, on_main, set_shown, view_of, HOLD, PARKED, TABS};

pub fn place(
    window: &tauri::Window,
    tab: String,
    rect: (f64, f64, f64, f64),
) -> Result<(), String> {
    let label = window.label().to_string();
    // A raw pointer is not Send; the window outlives this call.
    let ns_window = window.ns_window().map_err(|e| e.to_string())? as usize;
    on_main(move |mtm| place_on_main(mtm, &tab, ns_window, label, rect)).map_err(|r| r.message)?
}

fn place_on_main(
    mtm: MainThreadMarker,
    tab: &str,
    ns_window: usize,
    label: String,
    (x, y, width, height): (f64, f64, f64, f64),
) -> Result<(), String> {
    let view = view_of(tab).map_err(|_| "no_tab".to_string())?;
    // SAFETY: Tauri's NSWindow for the calling window, alive for this call.
    let window: &NSWindow = unsafe { &*(ns_window as *const NSWindow) };
    if !window.isVisible() {
        park(mtm, tab);
        return Ok(());
    }
    let content = window
        .contentView()
        .ok_or_else(|| "The window has no content view.".to_string())?;
    // The pane measured its rectangle in the app page's points, top-left
    // origin; the page is the content view's first subview.
    let in_page = NSRect::new(NSPoint::new(x, y), NSSize::new(width, height));
    let frame = match first_page(&content, &view) {
        Some(page) => page.convertRect_toView(in_page, Some(&content)),
        None => in_page,
    };
    move_into(&view, &content);
    view.setFrame(frame);
    set_shown(tab, Some(label));
    emit_tab(tab, false, None);
    Ok(())
}

/// Keep a tab in a window that is on screen; otherwise it stops drawing.
pub(super) fn ensure_on_screen(mtm: MainThreadMarker, tab: &str, view: &WKWebView) {
    if !view.window().is_some_and(|w| w.isVisible()) {
        park(mtm, tab);
    }
}

pub(super) fn park(mtm: MainThreadMarker, tab: &str) {
    let Ok(view) = view_of(tab) else {
        return;
    };
    let was_shown = TABS.with(|t| t.borrow().get(tab).is_some_and(|e| e.shown_in.is_some()));
    hold(mtm, &view);
    set_shown(tab, None);
    if was_shown {
        emit_tab(tab, false, None);
    }
}

pub(super) fn hold(mtm: MainThreadMarker, view: &WKWebView) {
    let window = hold_window(mtm);
    if let Some(content) = window.contentView() {
        move_into(view, &content);
    }
    view.setFrame(NSRect::new(
        NSPoint::new(0.0, 0.0),
        NSSize::new(PARKED.0, PARKED.1),
    ));
}

fn hold_window(mtm: MainThreadMarker) -> Retained<NSWindow> {
    if let Some(window) = HOLD.with(|h| h.borrow().clone()) {
        return window;
    }
    let rect = NSRect::new(NSPoint::new(0.0, 0.0), NSSize::new(1.0, 1.0));
    let window = unsafe {
        NSWindow::initWithContentRect_styleMask_backing_defer(
            NSWindow::alloc(mtm),
            rect,
            NSWindowStyleMask::Borderless,
            NSBackingStoreType::Buffered,
            false,
        )
    };
    unsafe { window.setReleasedWhenClosed(false) };
    window.setAlphaValue(0.0);
    window.setIgnoresMouseEvents(true);
    window.setOpaque(false);
    window.setBackgroundColor(Some(&NSColor::clearColor()));
    window.setHasShadow(false);
    window.setExcludedFromWindowsMenu(true);
    // Hiding the app (Cmd+H) must not stop the pages drawing.
    window.setCanHide(false);
    window.setCollectionBehavior(
        NSWindowCollectionBehavior::Transient
            | NSWindowCollectionBehavior::IgnoresCycle
            | NSWindowCollectionBehavior::Stationary,
    );
    window.orderFrontRegardless();
    HOLD.with(|h| *h.borrow_mut() = Some(window.clone()));
    window
}

fn move_into(view: &WKWebView, parent: &NSView) {
    let here = unsafe { view.superview() }
        .is_some_and(|s| std::ptr::eq(&*s as *const NSView, parent as *const NSView));
    if !here {
        view.removeFromSuperview();
        parent.addSubview(view);
    }
}

/// The app's own page in a window's content view: the first subview that is
/// not a tab.
fn first_page(content: &NSView, tab_view: &WKWebView) -> Option<Retained<NSView>> {
    let tab_ptr = tab_view as *const WKWebView as *const NSView;
    content
        .subviews()
        .iter()
        .find(|v| !std::ptr::eq(&**v as *const NSView, tab_ptr) && !is_tab_view(v))
}

fn is_tab_view(view: &NSView) -> bool {
    let ptr = view as *const NSView;
    TABS.with(|t| {
        t.borrow()
            .values()
            .any(|e| std::ptr::eq(&*e.view as *const WKWebView as *const NSView, ptr))
    })
}
