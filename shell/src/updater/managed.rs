//! The machine policy's `updates:` section (TD-5419).
//!
//! The updater keeps its own settings and never asks the daemon, so it
//! reads the policy file itself, with the daemon's rules. Nothing here is
//! cached: every caller reads the file again, so an edit takes effect at the
//! next check without a restart.

use std::path::{Path, PathBuf};

use serde_yml::{Mapping, Value};

use super::plan::{
    self, compare_versions, managed_toggle_detail, off_line_detail, policy_broken_detail, Release,
};

#[cfg(windows)]
#[path = "managed_windows.rs"]
mod windows;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UpdatePolicy {
    /// No policy file, or one with nothing to say about updates.
    None,
    /// The file is not the organisation's to speak through: this user could
    /// have written it, or that could not be ruled out. Treated as absent.
    Ignored(String),
    /// The organisation's file, but unusable. Updates stop rather than guess.
    Broken(String),
    Set {
        automatic: Option<bool>,
        /// `A` or `A.B`, without the optional `.x`.
        channel_pin: Option<String>,
    },
}

/// One reading of the policy, with the path its messages name.
#[derive(Debug, Clone)]
pub struct Managed {
    pub path: PathBuf,
    pub updates: UpdatePolicy,
}

impl Managed {
    /// The background check: the policy's word, else the user's own.
    pub fn automatic(&self, stored: bool) -> bool {
        match &self.updates {
            UpdatePolicy::Set { automatic, .. } => automatic.unwrap_or(stored),
            UpdatePolicy::Broken(_) => false,
            UpdatePolicy::None | UpdatePolicy::Ignored(_) => stored,
        }
    }

    pub fn pin(&self) -> Option<&str> {
        match &self.updates {
            UpdatePolicy::Set { channel_pin, .. } => channel_pin.as_deref(),
            _ => None,
        }
    }

    /// Why no check or install may run at all.
    pub fn broken_refusal(&self) -> Option<String> {
        match &self.updates {
            UpdatePolicy::Broken(reason) => Some(policy_broken_detail(&self.path, reason)),
            _ => None,
        }
    }

    /// Why this version may not be installed. Asked again at install time:
    /// the policy can change after a release was found or downloaded.
    pub fn install_refusal(&self, version: &str) -> Option<String> {
        self.broken_refusal().or_else(|| {
            self.pin()
                .filter(|pin| !on_line(version, pin))
                .map(|pin| off_line_detail(version, pin))
        })
    }

    /// Why the user's own on/off switch has no say. A broken file refuses
    /// too: a stored "on" would read back as off with no explanation.
    pub fn toggle_refusal(&self) -> Option<String> {
        match &self.updates {
            UpdatePolicy::Set {
                automatic: Some(_), ..
            } => Some(managed_toggle_detail(&self.path)),
            _ => self.broken_refusal(),
        }
    }

    pub fn store_preference(&self, data_dir: &Path, on: bool) -> Result<(), String> {
        match self.toggle_refusal() {
            Some(refusal) => Err(refusal),
            None => plan::store_automatic(data_dir, on),
        }
    }

    /// True when the pin is what keeps a newer release from being offered.
    pub fn holds_back(&self, releases: &[Release], current: &str) -> bool {
        self.pin().is_some_and(|pin| {
            releases.iter().any(|r| {
                !on_line(&r.version, pin)
                    && compare_versions(current, &r.version) == std::cmp::Ordering::Less
            })
        })
    }
}

/// Whole components only: `0.5` covers 0.5.14 and not 0.50.1.
pub fn on_line(version: &str, pin: &str) -> bool {
    let mut parts = version.split('.');
    pin.split('.').all(|want| {
        let want = want.parse::<u32>().ok();
        want.is_some() && parts.next().and_then(|have| have.parse::<u32>().ok()) == want
    })
}

/// The machine-wide location. Only an administrator can create it, and no
/// environment variable can point it somewhere else.
#[cfg(all(unix, not(target_os = "macos")))]
fn policy_path() -> Option<PathBuf> {
    Some(PathBuf::from("/etc/tst-desk/policy.yaml"))
}

#[cfg(target_os = "macos")]
fn policy_path() -> Option<PathBuf> {
    Some(PathBuf::from(
        "/Library/Application Support/TST Desk/policy.yaml",
    ))
}

#[cfg(windows)]
fn policy_path() -> Option<PathBuf> {
    windows::program_data().map(|dir| dir.join("TST Desk").join("policy.yaml"))
}

pub fn read() -> Managed {
    let managed = match policy_path() {
        Some(path) => Managed {
            updates: read_at(&path),
            path,
        },
        None => Managed {
            path: PathBuf::from("policy.yaml"),
            updates: UpdatePolicy::Ignored("the ProgramData folder could not be found".into()),
        },
    };
    match &managed.updates {
        UpdatePolicy::Ignored(reason) => {
            log::warn!("policy file {} ignored: {reason}", managed.path.display());
        }
        UpdatePolicy::Broken(reason) => {
            log::warn!("policy file {} is broken: {reason}", managed.path.display());
        }
        UpdatePolicy::None | UpdatePolicy::Set { .. } => {}
    }
    managed
}

pub fn read_at(path: &Path) -> UpdatePolicy {
    match std::fs::symlink_metadata(path) {
        Ok(link) => {
            if let Some(reason) = distrust(path, &link) {
                return UpdatePolicy::Ignored(reason);
            }
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return UpdatePolicy::None,
        Err(e) => return UpdatePolicy::Ignored(unchecked(&e)),
    }
    match std::fs::read_to_string(path) {
        Ok(text) => parse(&text),
        Err(e) => UpdatePolicy::Broken(e.to_string()),
    }
}

fn unchecked(e: &std::io::Error) -> String {
    format!("it could not be checked: {e}")
}

/// The ownership half of the trust rule, apart from the filesystem so that
/// a root-owned file can be described without creating one.
#[cfg(unix)]
fn unix_distrust(uid: u32, mode: u32, writable: bool) -> Option<&'static str> {
    if uid != 0 {
        Some("it is not owned by root")
    } else if mode & 0o022 != 0 {
        Some("its group or other users can write to it")
    } else if writable {
        Some("this user can write to it")
    } else {
        None
    }
}

#[cfg(unix)]
fn distrust(path: &Path, link: &std::fs::Metadata) -> Option<String> {
    use std::os::unix::ffi::OsStrExt;
    use std::os::unix::fs::MetadataExt;

    if link.file_type().is_symlink() && link.uid() != 0 {
        return Some("it is a symlink that root does not own".into());
    }
    let target = match std::fs::metadata(path) {
        Ok(target) => target,
        Err(e) => return Some(unchecked(&e)),
    };
    if !target.is_file() {
        return Some("it is not a regular file".into());
    }
    let Ok(c_path) = std::ffi::CString::new(path.as_os_str().as_bytes()) else {
        return Some("it could not be checked: the path holds a NUL byte".into());
    };
    // SAFETY: `c_path` is NUL-terminated and outlives the call.
    let writable = unsafe { libc::access(c_path.as_ptr(), libc::W_OK) } == 0;
    unix_distrust(target.uid(), target.mode(), writable).map(String::from)
}

#[cfg(windows)]
fn distrust(path: &Path, _link: &std::fs::Metadata) -> Option<String> {
    windows::distrust(path)
}

/// The daemon owns the contents of `lock` and `allow`; only their shape is
/// checked here, so that both readers agree on which files are broken.
pub fn parse(text: &str) -> UpdatePolicy {
    match parse_updates(text) {
        Ok(policy) => policy,
        Err(reason) => UpdatePolicy::Broken(reason),
    }
}

fn parse_updates(text: &str) -> Result<UpdatePolicy, String> {
    // One document, read as the daemon reads it: from_str refuses a second
    // document, and no explicit tag or key that is not text is taken
    // anywhere (review round 3: YAML 1.1 and 1.2 read those differently,
    // so both readers refuse them).
    if second_document(text) {
        return Err("it holds more than one YAML document".into());
    }
    let root: Value =
        serde_yml::from_str(text).map_err(|e| format!("it is not valid YAML: {e}"))?;
    common_form(&root)?;
    let root = match root {
        Value::Null => return Ok(UpdatePolicy::None),
        Value::Mapping(map) => map,
        _ => return Err("it is not a mapping of keys to values".into()),
    };
    only_keys(&root, &["lock", "allow", "updates"], "")?;
    for key in ["lock", "allow"] {
        if root
            .get(key)
            .is_some_and(|v| !matches!(v, Value::Mapping(_)))
        {
            return Err(format!("`{key}` must be a mapping"));
        }
    }
    let updates = match root.get("updates") {
        None | Some(Value::Null) => return Ok(UpdatePolicy::None),
        Some(Value::Mapping(map)) => map,
        Some(_) => return Err("`updates` must be a mapping".into()),
    };
    only_keys(updates, &["automatic", "channel_pin"], "updates.")?;
    // A null value is unset, as the daemon's validator reads it.
    let set = |key: &str| updates.get(key).filter(|v| !v.is_null());
    let automatic = set("automatic").map(policy_bool).transpose()?;
    let channel_pin = set("channel_pin").map(policy_pin).transpose()?;
    if automatic.is_none() && channel_pin.is_none() {
        return Ok(UpdatePolicy::None);
    }
    Ok(UpdatePolicy::Set {
        automatic,
        channel_pin,
    })
}

/// A document marker (`---` or `...` at the start of a line) after content:
/// this reader would take the first document, the daemon refuses the file.
fn second_document(text: &str) -> bool {
    // As the daemon's reader: a `---` after content starts another document
    // (even an empty one); a `...` only ends one, and content after it is
    // another document.
    let (mut content, mut ended) = (false, false);
    for line in text.lines() {
        let trimmed = line.trim();
        if line == "---" || line.starts_with("--- ") {
            if content {
                return true;
            }
        } else if line == "..." {
            ended = content;
        } else if !trimmed.is_empty() && !trimmed.starts_with('#') {
            if ended {
                return true;
            }
            content = true;
        }
    }
    false
}

fn common_form(value: &Value) -> Result<(), String> {
    match value {
        Value::Tagged(_) => Err("explicit YAML tags are not allowed".into()),
        // Keys are text in this reader's mapping already.
        Value::Mapping(map) => map.values().try_for_each(common_form),
        Value::Sequence(items) => items.iter().try_for_each(common_form),
        _ => Ok(()),
    }
}

fn only_keys(map: &Mapping, known: &[&str], prefix: &str) -> Result<(), String> {
    match map.keys().find(|key| !known.contains(&key.as_str())) {
        Some(key) => Err(format!("unknown key `{prefix}{key}`")),
        None => Ok(()),
    }
}

/// The spellings the daemon's validator takes as a boolean.
fn policy_bool(value: &Value) -> Result<bool, String> {
    let on = match value {
        Value::Bool(on) => Some(*on),
        // Words, not numbers: 0o1, 0b1 and 1_ read differently in YAML 1.1
        // and 1.2, so neither reader takes a number (review round 3).
        Value::String(s) => match s.to_ascii_lowercase().as_str() {
            "off" | "f" | "false" | "n" | "no" => Some(false),
            "on" | "t" | "true" | "y" | "yes" => Some(true),
            _ => None,
        },
        _ => None,
    };
    on.ok_or_else(|| "`updates.automatic` must be true or false".into())
}

/// A number is refused: YAML reads an unquoted 0.10 as 0.1.
fn policy_pin(value: &Value) -> Result<String, String> {
    let refused = || "`updates.channel_pin` must be a quoted version such as \"0.5\"".to_string();
    let Value::String(raw) = value else {
        return Err(refused());
    };
    let pin = raw.strip_suffix(".x").unwrap_or(raw);
    let parts: Vec<&str> = pin.split('.').collect();
    let numeric = |p: &&str| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit());
    if parts.len() > 2 || !parts.iter().all(numeric) {
        return Err(refused());
    }
    Ok(pin.to_string())
}

#[cfg(test)]
#[path = "managed_tests.rs"]
mod tests;
