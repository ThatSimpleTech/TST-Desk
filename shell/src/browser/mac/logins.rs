//! Signing in: where passwords were typed, and filling a saved login.
//!
//! A script in the browser's own script world tells the host when a password
//! field gets a value; the page cannot see that world, so it can neither
//! hide a sign-in nor fake one. The hosts are kept in
//! `{data_dir}/browser-password-hosts.json` (names only) so the daemon can
//! ask before the model acts on a site where the person is signed in.
//!
//! `fill_login` types a saved login into the page with the host's own keys.
//! The password comes from the daemon's keychain over the socket and goes
//! only to the page: never into a log, a reply or the model's view.

use std::cell::RefCell;
use std::collections::BTreeSet;
use std::path::PathBuf;

use objc2::runtime::ProtocolObject;
use objc2::{MainThreadMarker, MainThreadOnly};
use objc2_foundation::NSString;
use objc2_web_kit::{
    WKContentWorld, WKUserScript, WKUserScriptInjectionTime, WKWebViewConfiguration,
};
use serde_json::{json, Value};

use super::delegate::TabDelegate;
use super::requests::{click, keys, page_value};
use crate::browser::wire::{self, Button, Refusal, Secret};

/// The message the watching script posts, by name.
pub const HANDLER: &str = "tstPassword";

/// Posts the page's host once, the first time a password field has a value.
const PASSWORD_WATCH: &str = "(() => { let told = false; \
    document.addEventListener('input', (e) => { const t = e.target; \
    if (!told && t instanceof HTMLInputElement && t.type === 'password' && t.value) { \
    told = true; try { webkit.messageHandlers.tstPassword.postMessage(location.hostname); } \
    catch (_) {} } }, true); })();";

/// Selects what the focused field holds, so typing replaces it.
const SELECT_FOCUSED: &str =
    "(() => { const a = document.activeElement; if (a && a.select) a.select(); return true; })()";

const FILE: &str = "browser-password-hosts.json";

thread_local! {
    static HOSTS: RefCell<Option<BTreeSet<String>>> = const { RefCell::new(None) };
}

/// Have a new tab report the hosts where a password is typed.
pub fn watch_passwords(
    mtm: MainThreadMarker,
    config: &WKWebViewConfiguration,
    delegate: &TabDelegate,
) {
    let controller = unsafe { config.userContentController() };
    let world = unsafe { WKContentWorld::defaultClientWorld(mtm) };
    let script = unsafe {
        WKUserScript::initWithSource_injectionTime_forMainFrameOnly_inContentWorld(
            WKUserScript::alloc(mtm),
            &NSString::from_str(PASSWORD_WATCH),
            WKUserScriptInjectionTime::AtDocumentStart,
            false,
            &world,
        )
    };
    unsafe {
        controller.addUserScript(&script);
        controller.addScriptMessageHandler_contentWorld_name(
            ProtocolObject::from_ref(delegate),
            &world,
            &NSString::from_str(HANDLER),
        );
    }
}

fn file() -> Option<PathBuf> {
    crate::browser::data_dir().map(|d| d.join(FILE))
}

fn with_hosts<T>(f: impl FnOnce(&mut BTreeSet<String>) -> T) -> T {
    HOSTS.with(|cell| {
        let mut slot = cell.borrow_mut();
        let hosts = slot.get_or_insert_with(|| {
            file()
                .and_then(|p| std::fs::read(p).ok())
                .and_then(|bytes| serde_json::from_slice::<BTreeSet<String>>(&bytes).ok())
                .unwrap_or_default()
        });
        f(hosts)
    })
}

/// The hosts where a password was typed in this browser.
pub fn password_hosts() -> Vec<String> {
    with_hosts(|hosts| hosts.iter().cloned().collect())
}

/// The watching script's word: a password was typed on *host*.
pub(crate) fn password_typed(host: &str) {
    let host = host.trim().to_ascii_lowercase();
    if host.is_empty() || host.len() > 253 {
        return;
    }
    let saved = with_hosts(|hosts| {
        if hosts.insert(host) {
            serde_json::to_vec(hosts).ok()
        } else {
            None
        }
    });
    if let (Some(bytes), Some(path)) = (saved, file()) {
        if let Err(e) = std::fs::write(&path, bytes) {
            log::warn!("browser could not save where passwords were typed: {e}");
        }
    }
}

/// Where the sign-in fields are: centre points, and whether the username
/// field already holds this username.
fn find_fields(username: &str) -> String {
    let wanted = serde_json::to_string(username).unwrap_or_else(|_| "\"\"".into());
    format!(
        "(() => {{ const wanted = {wanted}; \
         const shown = (el) => {{ const r = el.getBoundingClientRect(); const s = getComputedStyle(el); \
           return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' \
           && !el.disabled && !el.readOnly; }}; \
         const inputs = [...document.querySelectorAll('input')].filter(shown); \
         const pw = inputs.find((i) => i.type === 'password'); \
         const textual = (i) => ['text', 'email', 'tel', ''].includes(i.type); \
         const named = (i) => /user|email|login|account|name|id/i.test( \
           [i.name, i.id, i.placeholder, i.getAttribute('aria-label')].join(' ')); \
         let user = inputs.find((i) => textual(i) && /username|email/i.test(i.autocomplete || '')); \
         if (!user) {{ const before = (pw ? inputs.slice(0, inputs.indexOf(pw)) : inputs) \
           .filter(textual).reverse(); user = before.find(named) || before[0]; }} \
         const at = (el) => {{ el.scrollIntoView({{ block: 'center' }}); const r = el.getBoundingClientRect(); \
           return [r.x + Math.min(r.width / 2, 40), r.y + r.height / 2]; }}; \
         return {{ user: user ? {{ at: at(user), same: user.value === wanted }} : null, \
           pw: pw ? {{ at: at(pw) }} : null }}; }})()"
    )
}

fn point(field: &Value) -> Option<(f64, f64)> {
    let at = field.get("at")?.as_array()?;
    Some((at.first()?.as_f64()?, at.get(1)?.as_f64()?))
}

/// Click into a field, select what it holds, and type *text* over it.
fn type_into(tab: &str, at: (f64, f64), text: &str) -> Result<(), Refusal> {
    click(tab, at, Button::Left, 1)?;
    page_value(tab, SELECT_FOCUSED)?;
    keys(tab, text.to_string(), None, Vec::new())
}

/// Type a saved login into the page's sign-in fields. A page that asks for
/// the username first gets only that; the model calls again on the next.
pub fn fill(tab: &str, username: &str, password: &Secret) -> Result<Value, Refusal> {
    let fields = page_value(tab, find_fields(username))?;
    let mut filled = Vec::new();
    if let Some(user) = fields.get("user").filter(|u| !u.is_null()) {
        if user.get("same") != Some(&Value::Bool(true)) {
            let at = point(user).ok_or_else(|| Refusal::new("failed", "The field moved."))?;
            type_into(tab, at, username)?;
        }
        filled.push("username");
    }
    if let Some(pw) = fields.get("pw").filter(|p| !p.is_null()) {
        let at = point(pw).ok_or_else(|| Refusal::new("failed", "The field moved."))?;
        type_into(tab, at, password.expose())?;
        filled.push("password");
    }
    if filled.is_empty() {
        return Err(Refusal::new(
            "no_form",
            "There is no sign-in form on this page. Open the sign-in page first.",
        ));
    }
    Ok(wire::ok(json!({ "filled": filled })))
}

#[cfg(test)]
mod tests {
    use super::find_fields;

    #[test]
    fn the_field_finder_carries_the_username_as_json_only() {
        let script = find_fields("a\"b');alert(1)//");
        assert!(script.contains(r#"const wanted = "a\"b');alert(1)//";"#));
    }
}
