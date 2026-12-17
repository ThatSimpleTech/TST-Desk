//! What the daemon may ask of the browser, checked before anything native runs.
//!
//! One JSON object per line each way over `browser.sock`. This file is
//! platform-free so the parsing and the URL guard are tested everywhere.

use serde::Deserialize;
use serde_json::{json, Value};
use tauri::Url;

pub use super::keys::{char_as_key, char_key_code, key_code, KEY_NAMES};

/// How long `open` and `go` wait for a page by default.
pub const DEFAULT_LOAD_MS: u64 = 30_000;
/// The longest any one request may wait.
pub const MAX_WAIT_MS: u64 = 120_000;
/// A request line longer than this is refused unread: requests are small.
pub const MAX_REQUEST_BYTES: usize = 1 << 20;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum GoAction {
    Back,
    Forward,
    Reload,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Button {
    Left,
    Right,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Modifier {
    Cmd,
    Shift,
    Alt,
    Ctrl,
}

/// A request as it arrives. `tab` is checked by [`Request::parse`].
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(tag = "op", rename_all = "lowercase", deny_unknown_fields)]
pub enum Request {
    Status,
    Open {
        tab: String,
        url: String,
        timeout_ms: Option<u64>,
        /// For a `file:` page, the folder it may read; its own folder if absent.
        read_access: Option<String>,
    },
    Go {
        tab: String,
        action: GoAction,
        timeout_ms: Option<u64>,
    },
    Eval {
        tab: String,
        script: String,
    },
    Snapshot {
        tab: String,
    },
    Click {
        tab: String,
        x: f64,
        y: f64,
        button: Option<Button>,
        count: Option<u8>,
    },
    Keys {
        tab: String,
        text: Option<String>,
        key: Option<String>,
        modifiers: Option<Vec<Modifier>>,
    },
    Close {
        tab: String,
    },
    #[serde(rename = "fill_login")]
    FillLogin {
        tab: String,
        username: String,
        password: Secret,
    },
}

/// A password on its way to a page. It prints as stars, so a request that
/// reaches a log or a test failure never shows it.
#[derive(Clone, PartialEq, Deserialize)]
#[serde(transparent)]
pub struct Secret(String);

impl Secret {
    pub fn expose(&self) -> &str {
        &self.0
    }
}

impl std::fmt::Debug for Secret {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Secret(***)")
    }
}

/// A refusal: the code the daemon maps, and words for the model.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Refusal {
    pub code: &'static str,
    pub message: String,
}

impl Refusal {
    pub fn new(code: &'static str, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
        }
    }

    pub fn to_json(&self) -> Value {
        json!({ "ok": false, "code": self.code, "message": self.message })
    }
}

/// A successful reply: `ok: true` plus the given fields.
pub fn ok(mut fields: Value) -> Value {
    if let Value::Object(map) = &mut fields {
        map.insert("ok".into(), Value::Bool(true));
        fields
    } else {
        json!({ "ok": true })
    }
}

impl Request {
    /// Parse and check one request line.
    pub fn parse(line: &str) -> Result<Self, Refusal> {
        let req: Request = serde_json::from_str(line)
            .map_err(|e| Refusal::new("bad_request", format!("Not a browser request: {e}")))?;
        if let Some(tab) = req.tab() {
            check_tab(tab)?;
        }
        match &req {
            Request::Open {
                url, read_access, ..
            } => {
                parse_url(url)?;
                if read_access.as_deref().is_some_and(|p| !p.starts_with('/')) {
                    return Err(Refusal::new(
                        "bad_request",
                        "read_access is a full folder path.",
                    ));
                }
            }
            Request::FillLogin { password, .. } => {
                if password.expose().is_empty() {
                    return Err(Refusal::new(
                        "bad_request",
                        "The saved login has no password.",
                    ));
                }
            }
            Request::Click { x, y, count, .. } => {
                if !x.is_finite() || !y.is_finite() || *x < 0.0 || *y < 0.0 {
                    return Err(Refusal::new("bad_request", "x and y must be page points."));
                }
                if !matches!(count, None | Some(1) | Some(2)) {
                    return Err(Refusal::new("bad_request", "count is 1 or 2."));
                }
            }
            Request::Keys { text, key, .. } => {
                if let Some(name) = key {
                    if key_code(name).is_none() {
                        return Err(Refusal::new(
                            "bad_request",
                            format!("Unknown key {name:?}. Keys: {}.", KEY_NAMES.join(", ")),
                        ));
                    }
                }
                if text.as_deref().unwrap_or("").is_empty() && key.is_none() {
                    return Err(Refusal::new("bad_request", "Give text, a key, or both."));
                }
            }
            _ => {}
        }
        Ok(req)
    }

    pub fn tab(&self) -> Option<&str> {
        match self {
            Request::Status => None,
            Request::Open { tab, .. }
            | Request::Go { tab, .. }
            | Request::Eval { tab, .. }
            | Request::Snapshot { tab }
            | Request::Click { tab, .. }
            | Request::Keys { tab, .. }
            | Request::FillLogin { tab, .. }
            | Request::Close { tab } => Some(tab),
        }
    }
}

/// A chat's session id: letters, digits, `-` and `_`, up to 64.
pub fn check_tab(tab: &str) -> Result<(), Refusal> {
    let fine = !tab.is_empty()
        && tab.len() <= 64
        && tab
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_');
    if fine {
        Ok(())
    } else {
        Err(Refusal::new(
            "bad_request",
            "tab must be a chat's session id.",
        ))
    }
}

/// The address a tab is sent to: any absolute address, local files too. Only
/// text that is not an address, or a web address with no host, is refused.
pub fn parse_url(raw: &str) -> Result<Url, Refusal> {
    let not_an_address = || Refusal::new("bad_request", format!("{raw:?} is not an address."));
    let url = Url::parse(raw.trim()).map_err(|_| not_an_address())?;
    if matches!(url.scheme(), "http" | "https") && url.host_str().is_none() {
        return Err(not_an_address());
    }
    Ok(url)
}

/// The waits a request may ask for, capped.
pub fn wait_ms(asked: Option<u64>) -> u64 {
    asked.unwrap_or(DEFAULT_LOAD_MS).min(MAX_WAIT_MS)
}

/// The page script that runs *expression* and hands back its JSON value, or
/// the error it threw. Run in the browser's own script world, so a page that
/// replaces `JSON.stringify` cannot change what comes back.
pub fn eval_wrapper(expression: &str) -> String {
    format!(
        "JSON.stringify((() => {{ try {{ return {{ v: ({expression}) }}; }} \
         catch (e) {{ return {{ e: String((e && e.message) || e) }}; }} }})())"
    )
}

/// The reply to an `eval`, from the wrapper's JSON text.
pub fn eval_reply(text: &str) -> Value {
    match serde_json::from_str::<Value>(text) {
        Ok(Value::Object(map)) => {
            if let Some(err) = map.get("e") {
                let message = err.as_str().unwrap_or("The script failed.").to_string();
                Refusal::new("script_error", message).to_json()
            } else {
                ok(json!({ "value": map.get("v").cloned().unwrap_or(Value::Null) }))
            }
        }
        _ => Refusal::new("script_error", "The script's result could not be read.").to_json(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn refused(line: &str) -> &'static str {
        Request::parse(line).unwrap_err().code
    }

    #[test]
    fn each_op_parses() {
        assert_eq!(
            Request::parse(r#"{"op":"status"}"#).unwrap(),
            Request::Status
        );
        let open = Request::parse(r#"{"op":"open","tab":"s-1","url":"https://example.com"}"#);
        assert!(matches!(
            open,
            Ok(Request::Open {
                timeout_ms: None,
                ..
            })
        ));
        let go = Request::parse(r#"{"op":"go","tab":"s1","action":"back"}"#).unwrap();
        assert!(matches!(
            go,
            Request::Go {
                action: GoAction::Back,
                ..
            }
        ));
        let click = Request::parse(r#"{"op":"click","tab":"s1","x":10,"y":20.5,"count":2}"#);
        assert!(matches!(click, Ok(Request::Click { count: Some(2), .. })));
        let keys = Request::parse(
            r#"{"op":"keys","tab":"s1","text":"hi","key":"Enter","modifiers":["cmd"]}"#,
        )
        .unwrap();
        assert!(matches!(keys, Request::Keys { .. }));
        assert!(Request::parse(r#"{"op":"eval","tab":"s1","script":"1+1"}"#).is_ok());
        assert!(Request::parse(r#"{"op":"snapshot","tab":"s1"}"#).is_ok());
        assert!(Request::parse(r#"{"op":"close","tab":"s1"}"#).is_ok());
        let open = Request::parse(
            r#"{"op":"open","tab":"s1","url":"file:///w/a.html","read_access":"/w"}"#,
        );
        assert!(matches!(
            open,
            Ok(Request::Open {
                read_access: Some(_),
                ..
            })
        ));
        let fill = Request::parse(
            r#"{"op":"fill_login","tab":"s1","username":"someone","password":"hunter2"}"#,
        )
        .unwrap();
        assert!(
            matches!(&fill, Request::FillLogin { password, .. } if password.expose() == "hunter2")
        );
        // A password never prints.
        assert!(!format!("{fill:?}").contains("hunter2"));
    }

    #[test]
    fn bad_requests_are_refused_before_anything_runs() {
        assert_eq!(refused("not json"), "bad_request");
        assert_eq!(refused(r#"{"op":"fly","tab":"s1"}"#), "bad_request");
        assert_eq!(refused(r#"{"op":"snapshot"}"#), "bad_request");
        assert_eq!(refused(r#"{"op":"snapshot","tab":"../x"}"#), "bad_request");
        assert_eq!(refused(r#"{"op":"snapshot","tab":""}"#), "bad_request");
        let long = format!(r#"{{"op":"snapshot","tab":"{}"}}"#, "a".repeat(65));
        assert_eq!(refused(&long), "bad_request");
        assert_eq!(
            refused(r#"{"op":"snapshot","tab":"s1","extra":1}"#),
            "bad_request"
        );
        assert_eq!(
            refused(r#"{"op":"click","tab":"s1","x":-1,"y":2}"#),
            "bad_request"
        );
        assert_eq!(
            refused(r#"{"op":"click","tab":"s1","x":1,"y":2,"count":3}"#),
            "bad_request"
        );
        assert_eq!(
            refused(r#"{"op":"keys","tab":"s1","key":"F13"}"#),
            "bad_request"
        );
        assert_eq!(
            refused(r#"{"op":"keys","tab":"s1","text":""}"#),
            "bad_request"
        );
    }

    #[test]
    fn any_address_opens() {
        for url in [
            "https://example.com/a?b=c",
            "http://localhost:8791/",
            "about:blank",
            "file:///Users/someone/site/index.html",
            "data:text/html,hi",
        ] {
            assert!(parse_url(url).is_ok(), "{url}");
        }
        for not_one in ["example.com", "http://", "", "not an address"] {
            assert_eq!(
                parse_url(not_one).unwrap_err().code,
                "bad_request",
                "{not_one}"
            );
        }
        assert!(Request::parse(r#"{"op":"open","tab":"s1","url":"file:///etc/hosts"}"#).is_ok());
    }

    #[test]
    fn waits_are_capped() {
        assert_eq!(wait_ms(None), DEFAULT_LOAD_MS);
        assert_eq!(wait_ms(Some(500)), 500);
        assert_eq!(wait_ms(Some(u64::MAX)), MAX_WAIT_MS);
    }

    #[test]
    fn eval_replies_carry_the_value_or_the_error() {
        assert_eq!(
            eval_reply(r#"{"v":{"a":1}}"#),
            json!({"ok": true, "value": {"a": 1}})
        );
        assert_eq!(eval_reply("{}"), json!({"ok": true, "value": null}));
        assert_eq!(eval_reply(r#"{"e":"boom"}"#)["code"], "script_error");
        assert_eq!(eval_reply("nope")["code"], "script_error");
        assert!(eval_wrapper("document.title").contains("return { v: (document.title) }"));
    }
}
