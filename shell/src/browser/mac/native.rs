//! The native verbs on a tab: page script, screenshot, click, keys.
//!
//! Clicks and keys are AppKit events handed to the page view, which pages
//! see as the person's own (`isTrusted`), unlike events made in page script.

use std::sync::mpsc::{channel, Receiver};

use block2::RcBlock;
use objc2::runtime::AnyObject;
use objc2::MainThreadMarker;
use objc2_app_kit::{
    NSBitmapImageFileType, NSBitmapImageRep, NSEvent, NSEventModifierFlags, NSEventType, NSImage,
};
use objc2_foundation::{NSDictionary, NSError, NSNumber, NSPoint, NSProcessInfo, NSString};
use objc2_web_kit::{WKContentWorld, WKSnapshotConfiguration, WKWebView};
use serde_json::Value;

use crate::browser::wire::{self, Button, Modifier, Refusal};

/// The tag of the element that has focus, lower case, or "".
pub const FOCUSED: &str =
    "document.activeElement ? document.activeElement.tagName.toLowerCase() : ''";

/// Counts the mouse-ups and key-ups the page has received, in the browser's
/// own script world (the page cannot see or change it), and answers
/// `[mouse-ups, key-ups]`. A new page starts from nothing; an answer of
/// `null` means the page changed under the input.
pub const COUNT_INPUT: &str = "(() => { if (!window.__tstInput) { const c = { up: 0, keys: 0 }; \
    window.__tstInput = c; addEventListener('mouseup', () => c.up++, true); \
    addEventListener('keyup', () => c.keys++, true); } \
    return [window.__tstInput.up, window.__tstInput.keys]; })()";

/// The counts without starting them: `null` on a page that has none.
pub const INPUT_SO_FAR: &str =
    "window.__tstInput ? [window.__tstInput.up, window.__tstInput.keys] : null";

/// A screenshot: PNG bytes and the page's size in points.
pub type Shot = Result<(Vec<u8>, f64, f64), String>;

/// Run *expression* in the browser's own script world and hand its eval
/// reply to *done*. The page shares the DOM with that world but not its
/// globals, so it cannot change what comes back.
pub fn eval_with(
    mtm: MainThreadMarker,
    view: &WKWebView,
    expression: &str,
    done: impl Fn(Value) + 'static,
) {
    let block = RcBlock::new(move |value: *mut AnyObject, error: *mut NSError| {
        let reply = if !value.is_null() {
            match unsafe { &*value }.downcast_ref::<NSString>() {
                Some(text) => wire::eval_reply(&text.to_string()),
                None => {
                    Refusal::new("script_error", "The script's result could not be read.").to_json()
                }
            }
        } else if !error.is_null() {
            let error = unsafe { &*error };
            Refusal::new("script_error", error.localizedDescription().to_string()).to_json()
        } else {
            wire::eval_reply("{}")
        };
        done(reply);
    });
    let world = unsafe { WKContentWorld::defaultClientWorld(mtm) };
    let script = NSString::from_str(&wire::eval_wrapper(expression));
    unsafe {
        view.evaluateJavaScript_inFrame_inContentWorld_completionHandler(
            &script,
            None,
            &world,
            Some(&block),
        );
    }
}

pub fn eval(mtm: MainThreadMarker, view: &WKWebView, expression: &str) -> Receiver<Value> {
    let (tx, rx) = channel();
    eval_with(mtm, view, expression, move |reply| {
        let _ = tx.send(reply);
    });
    rx
}

pub fn snapshot(mtm: MainThreadMarker, view: &WKWebView) -> Receiver<Shot> {
    let (tx, rx) = channel();
    let bounds = view.bounds();
    let (width, height) = (bounds.size.width, bounds.size.height);
    let scale = view.window().map(|w| w.backingScaleFactor()).unwrap_or(1.0);
    let config = unsafe { WKSnapshotConfiguration::new(mtm) };
    unsafe {
        config.setRect(bounds);
        // The width is in points and the image comes back at the screen's
        // scale, so width/scale points is one pixel per page point: the
        // image's coordinates are the ones a click takes (measured).
        config.setSnapshotWidth(Some(&NSNumber::new_f64(width / scale.max(1.0))));
    }
    let block = RcBlock::new(move |image: *mut NSImage, error: *mut NSError| {
        let shot = if image.is_null() {
            let why = if error.is_null() {
                "no image".to_string()
            } else {
                unsafe { &*error }.localizedDescription().to_string()
            };
            Err(format!("The screenshot failed: {why}"))
        } else {
            png_of(unsafe { &*image })
                .map(|png| (png, width, height))
                .ok_or_else(|| "The screenshot could not be saved as PNG.".to_string())
        };
        let _ = tx.send(shot);
    });
    unsafe { view.takeSnapshotWithConfiguration_completionHandler(Some(&config), &block) };
    rx
}

fn png_of(image: &NSImage) -> Option<Vec<u8>> {
    let tiff = image.TIFFRepresentation()?;
    let rep = NSBitmapImageRep::imageRepWithData(&tiff)?;
    let png = unsafe {
        rep.representationUsingType_properties(NSBitmapImageFileType::PNG, &NSDictionary::new())
    }?;
    Some(png.to_vec())
}

/// Send a click at a page point. AppKit queues mouse events and hands the
/// page one at a time, so the click has not landed when this returns: the
/// caller watches the page's input counts (see [`COUNT_INPUT`]).
pub fn send_click(
    view: &WKWebView,
    (x, y): (f64, f64),
    button: Button,
    count: u8,
) -> Result<(), Refusal> {
    let number = window_number(view)?;
    let at = view.convertPoint_toView(NSPoint::new(x, y), None);
    let (down, up) = match button {
        Button::Left => (NSEventType::LeftMouseDown, NSEventType::LeftMouseUp),
        Button::Right => (NSEventType::RightMouseDown, NSEventType::RightMouseUp),
    };
    if let Some(moved) = mouse(NSEventType::MouseMoved, at, number, 0) {
        view.mouseMoved(&moved);
    }
    for n in 1..=isize::from(count.max(1)) {
        let (Some(d), Some(u)) = (mouse(down, at, number, n), mouse(up, at, number, n)) else {
            return Err(Refusal::new("failed", "The click could not be made."));
        };
        match button {
            Button::Left => {
                view.mouseDown(&d);
                view.mouseUp(&u);
            }
            Button::Right => {
                view.rightMouseDown(&d);
                view.rightMouseUp(&u);
            }
        }
    }
    Ok(())
}

/// Give the tab the keyboard. A key sent while focus is still moving is
/// lost (measured), so the caller makes a round trip to the page before
/// sending any.
pub fn take_keyboard(view: &WKWebView) -> Result<(), Refusal> {
    let window = view
        .window()
        .ok_or_else(|| Refusal::new("failed", "The tab is not in a window."))?;
    window.makeFirstResponder(Some(view));
    Ok(())
}

/// Type *text*, then press *key*; returns how many keys were sent. Like
/// clicks, they are queued and land one by one after this returns.
pub fn send_keys(
    view: &WKWebView,
    text: &str,
    key: Option<&str>,
    modifiers: &[Modifier],
) -> Result<u64, Refusal> {
    let number = window_number(view)?;
    let mut sent = 0;
    for c in text.chars() {
        match wire::char_as_key(c) {
            Some(name) => press(view, number, name, NSEventModifierFlags::empty()),
            None => type_char(view, number, c),
        }
        sent += 1;
    }
    if let Some(name) = key {
        press(view, number, name, flags(modifiers));
        sent += 1;
    }
    Ok(sent)
}

fn window_number(view: &WKWebView) -> Result<isize, Refusal> {
    view.window()
        .map(|w| w.windowNumber())
        .ok_or_else(|| Refusal::new("failed", "The tab is not in a window."))
}

fn now() -> f64 {
    NSProcessInfo::processInfo().systemUptime()
}

fn mouse(
    kind: NSEventType,
    at: NSPoint,
    window_number: isize,
    clicks: isize,
) -> Option<objc2::rc::Retained<NSEvent>> {
    NSEvent::mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure(
        kind,
        at,
        NSEventModifierFlags::empty(),
        now(),
        window_number,
        None,
        0,
        clicks,
        1.0,
    )
}

fn key_event(
    kind: NSEventType,
    window_number: isize,
    chars: &str,
    code: u16,
    flags: NSEventModifierFlags,
) -> Option<objc2::rc::Retained<NSEvent>> {
    let chars = NSString::from_str(chars);
    NSEvent::keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode(
        kind,
        NSPoint::new(0.0, 0.0),
        flags,
        now(),
        window_number,
        None,
        &chars,
        &chars,
        false,
        code,
    )
}

fn send_key(
    view: &WKWebView,
    window_number: isize,
    chars: &str,
    code: u16,
    flags: NSEventModifierFlags,
) {
    let down = key_event(NSEventType::KeyDown, window_number, chars, code, flags);
    let up = key_event(NSEventType::KeyUp, window_number, chars, code, flags);
    if let (Some(down), Some(up)) = (down, up) {
        view.keyDown(&down);
        view.keyUp(&up);
    }
}

fn type_char(view: &WKWebView, window_number: isize, c: char) {
    let mut buf = [0u8; 4];
    let code = wire::char_key_code(c);
    send_key(
        view,
        window_number,
        c.encode_utf8(&mut buf),
        code,
        NSEventModifierFlags::empty(),
    );
}

fn press(view: &WKWebView, window_number: isize, name: &str, flags: NSEventModifierFlags) {
    if let Some((code, chars)) = wire::key_code(name) {
        send_key(view, window_number, chars, code, flags);
    }
}

fn flags(modifiers: &[Modifier]) -> NSEventModifierFlags {
    modifiers
        .iter()
        .fold(NSEventModifierFlags::empty(), |all, m| {
            all | match m {
                Modifier::Cmd => NSEventModifierFlags::Command,
                Modifier::Shift => NSEventModifierFlags::Shift,
                Modifier::Alt => NSEventModifierFlags::Option,
                Modifier::Ctrl => NSEventModifierFlags::Control,
            }
        })
}
