//! The daemon's requests over `browser.sock`, answered on the socket's
//! threads. Native work hops to the main thread with [`on_main`].

use std::sync::mpsc::{Receiver, RecvTimeoutError};
use std::time::{Duration, Instant};

use base64::Engine;
use serde_json::{json, Value};

use super::{
    add_waiter, ensure_on_screen, ensure_tab, info, is_stopped, load, logins, native, on_main,
    ready_view, tab_ids, view_of, wait, LoadResult, ReadAccess,
};
use crate::browser::wire::{self, Button, GoAction, Modifier, Refusal, Request};
use crate::browser::TabInfo;

/// How long a click may take to reach the page before the answer goes anyway.
const CLICK_LANDS: Duration = Duration::from_secs(3);
/// The same for keys, plus a little per key.
const KEYS_LAND: Duration = Duration::from_secs(2);

pub fn handle(req: Request) -> Value {
    run(req).unwrap_or_else(|refusal| refusal.to_json())
}

fn run(req: Request) -> Result<Value, Refusal> {
    if let Some(tab) = req.tab() {
        // The person's Stop holds until Resume, whatever the daemon asks.
        let t = tab.to_string();
        if !matches!(req, Request::Close { .. }) && on_main(move |_| is_stopped(&t))? {
            return Err(Refusal::new(
                "stopped",
                "The person stopped the browser for this chat. Ask them to press Resume in the \
                 Browser pane; do not try again until they do.",
            ));
        }
    }
    match req {
        Request::Status => on_main(|_| {
            let tabs: Vec<TabInfo> = tab_ids().iter().filter_map(|t| info(t)).collect();
            wire::ok(json!({
                "platform": "macos",
                "tabs": tabs,
                "password_hosts": logins::password_hosts(),
            }))
        }),
        Request::Open {
            tab,
            url,
            timeout_ms,
            read_access,
        } => {
            let url = wire::parse_url(&url)?.to_string();
            let t = tab.clone();
            let rx = on_main(move |mtm| {
                let view = ensure_tab(mtm, &t, "model");
                ensure_on_screen(mtm, &t, &view);
                let rx = add_waiter(&t);
                let access = read_access.map_or(ReadAccess::OwnFolder, ReadAccess::Folder);
                load(&view, &url, access);
                rx
            })?;
            await_load(&tab, rx, wire::wait_ms(timeout_ms))
        }
        Request::Go {
            tab,
            action,
            timeout_ms,
        } => {
            let t = tab.clone();
            let rx = on_main(move |_| go(&t, action))??;
            await_load(&tab, rx, wire::wait_ms(timeout_ms))
        }
        Request::Eval { tab, script } => page_reply(&tab, script),
        Request::Snapshot { tab } => {
            let rx = on_main(move |mtm| {
                let view = ready_view(mtm, &tab)?;
                Ok::<_, Refusal>(native::snapshot(mtm, &view))
            })??;
            let (png, width, height) = wait(rx)?.map_err(|why| Refusal::new("failed", why))?;
            Ok(wire::ok(json!({
                "png": base64::engine::general_purpose::STANDARD.encode(png),
                "width": width.round(),
                "height": height.round(),
            })))
        }
        Request::Click {
            tab,
            x,
            y,
            button,
            count,
        } => {
            let focused = click(
                &tab,
                (x, y),
                button.unwrap_or(Button::Left),
                count.unwrap_or(1),
            )?;
            Ok(wire::ok(json!({ "focused": focused })))
        }
        Request::Keys {
            tab,
            text,
            key,
            modifiers,
        } => {
            let text = text.unwrap_or_default();
            let typed = text.chars().count();
            keys(&tab, text, key, modifiers.unwrap_or_default())?;
            Ok(wire::ok(json!({ "typed": typed })))
        }
        Request::FillLogin {
            tab,
            username,
            password,
        } => logins::fill(&tab, &username, &password),
        Request::Close { tab } => on_main(move |_| {
            super::close(&tab);
            wire::ok(json!({}))
        }),
    }
}

/// The eval reply for *script*, in the browser's own script world.
fn page_reply(tab: &str, script: String) -> Result<Value, Refusal> {
    let t = tab.to_string();
    let rx = on_main(move |mtm| {
        let view = ready_view(mtm, &t)?;
        Ok::<_, Refusal>(native::eval(mtm, &view, &script))
    })??;
    wait(rx)
}

/// One page script's value, or its error as a refusal.
pub(super) fn page_value(tab: &str, script: impl Into<String>) -> Result<Value, Refusal> {
    let reply = page_reply(tab, script.into())?;
    if reply["ok"] == Value::Bool(true) {
        Ok(reply["value"].clone())
    } else {
        Err(Refusal::new(
            "script_error",
            reply["message"].as_str().unwrap_or(""),
        ))
    }
}

/// Click and wait for the click to reach the page; answers what has focus.
pub(super) fn click(
    tab: &str,
    at: (f64, f64),
    button: Button,
    count: u8,
) -> Result<String, Refusal> {
    let (ups, _) = input_counts(tab, native::COUNT_INPUT)?.unwrap_or((0, 0));
    let t = tab.to_string();
    on_main(move |mtm| {
        let view = ready_view(mtm, &t)?;
        native::send_click(&view, at, button, count)
    })??;
    await_input(tab, (ups + u64::from(count), 0), CLICK_LANDS);
    let focused = page_value(tab, native::FOCUSED)?;
    Ok(focused.as_str().unwrap_or("").to_string())
}

/// Type *text* and press *key*, and wait for the keys to reach the page.
pub(super) fn keys(
    tab: &str,
    text: String,
    key: Option<String>,
    modifiers: Vec<Modifier>,
) -> Result<(), Refusal> {
    let t = tab.to_string();
    on_main(move |mtm| {
        let view = ready_view(mtm, &t)?;
        native::take_keyboard(&view)
    })??;
    // The count's round trip also lets the keyboard settle on the tab.
    let (_, before) = input_counts(tab, native::COUNT_INPUT)?.unwrap_or((0, 0));
    let t = tab.to_string();
    let sent = on_main(move |mtm| {
        let view = ready_view(mtm, &t)?;
        native::send_keys(&view, &text, key.as_deref(), &modifiers)
    })??;
    let allow = KEYS_LAND + Duration::from_millis(30 * sent);
    await_input(tab, (0, before + sent), allow);
    Ok(())
}

/// `(mouse-ups, key-ups)` the page has had, or `None` on a page without the
/// counts: a new page, since the input changed it.
fn input_counts(tab: &str, script: &'static str) -> Result<Option<(u64, u64)>, Refusal> {
    let value = page_value(tab, script)?;
    Ok(value
        .as_array()
        .and_then(|pair| Some((pair.first()?.as_u64()?, pair.get(1)?.as_u64()?))))
}

/// Wait until the page has had *want* input, a new page replaced it, or the
/// time is up. The input is sent either way; this only times the answer.
fn await_input(tab: &str, want: (u64, u64), allow: Duration) {
    let deadline = Instant::now() + allow;
    while Instant::now() < deadline {
        match input_counts(tab, native::INPUT_SO_FAR) {
            Ok(Some((ups, keys))) if ups < want.0 || keys < want.1 => {}
            _ => return,
        }
        std::thread::sleep(Duration::from_millis(15));
    }
}

/// Wait for the load a request started; a page still loading at the
/// deadline is an answer, not an error.
fn await_load(tab: &str, rx: Receiver<LoadResult>, ms: u64) -> Result<Value, Refusal> {
    match rx.recv_timeout(Duration::from_millis(ms)) {
        Ok(Err(why)) => return Err(Refusal::new("failed", why)),
        Ok(Ok(())) | Err(RecvTimeoutError::Timeout) | Err(RecvTimeoutError::Disconnected) => {}
    }
    let t = tab.to_string();
    let info =
        on_main(move |_| info(&t))?.ok_or_else(|| Refusal::new("no_tab", "The tab was closed."))?;
    Ok(wire::ok(json!({
        "url": info.url,
        "title": info.title,
        "loading": info.loading,
        "downloads": info.downloads,
    })))
}

pub(super) fn go(tab: &str, action: GoAction) -> Result<Receiver<LoadResult>, Refusal> {
    let view = view_of(tab)?;
    let possible = match action {
        GoAction::Back => unsafe { view.canGoBack() },
        GoAction::Forward => unsafe { view.canGoForward() },
        GoAction::Reload => unsafe { view.URL() }.is_some(),
    };
    if !possible {
        return Err(Refusal::new(
            "failed",
            match action {
                GoAction::Back => "There is no page to go back to.",
                GoAction::Forward => "There is no page to go forward to.",
                GoAction::Reload => "There is no page to reload.",
            },
        ));
    }
    let rx = add_waiter(tab);
    unsafe {
        let _ = match action {
            GoAction::Back => view.goBack(),
            GoAction::Forward => view.goForward(),
            GoAction::Reload => view.reload(),
        };
    }
    Ok(rx)
}
