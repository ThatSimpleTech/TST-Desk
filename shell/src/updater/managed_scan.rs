//! The policy file's lines the daemon reads too, read the same way (TD-5419).
//!
//! A line-for-line port of `core/tstd/managed_scan.py`: the `updates:`
//! block and the `network` keys pinned under `lock:`. Two YAML readers
//! disagree on odd files, so both sides use this one rule instead, and one
//! fixture (`core/tests/fixtures/managed_scan_cases.txt`) pins both. The
//! rule is described in the Python module.

use std::collections::BTreeMap;

const TRUE: [&str; 5] = ["on", "t", "true", "y", "yes"];
const FALSE: [&str; 5] = ["off", "f", "false", "n", "no"];
const UNSET: [&str; 5] = ["", "~", "null", "Null", "NULL"];
const NETWORK: [&str; 2] = ["proxy", "ca_file"];

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Scan {
    pub automatic: Option<bool>,
    pub channel_pin: Option<String>,
    /// Why the updates block cannot be read; automatic updates are off then.
    pub updates_problem: Option<String>,
    /// `network.<key>` to the pinned value (`None`: pinned to none).
    pub network: BTreeMap<String, Option<String>>,
    pub network_problem: Option<String>,
}

fn lines(text: &str) -> Vec<&str> {
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    text.split('\n')
        .map(|line| line.strip_suffix('\r').unwrap_or(line))
        .collect()
}

fn strip(text: &str) -> &str {
    text.trim_matches(|c| c == ' ' || c == '\t')
}

fn skipped(line: &str) -> bool {
    let stripped = strip(line);
    stripped.is_empty() || stripped.starts_with('#')
}

fn is_top(line: &str) -> bool {
    !skipped(line) && !line.starts_with([' ', '\t'])
}

fn indent(line: &str) -> &str {
    let rest = line.trim_start_matches([' ', '\t']);
    &line[..line.len() - rest.len()]
}

/// `(value, quoted)` with any trailing comment dropped, or `None` when it
/// is not one plain or quoted scalar.
fn value(raw: &str) -> Option<(String, bool)> {
    let raw = strip(raw);
    if let Some(quote) = raw.chars().next().filter(|c| *c == '\'' || *c == '"') {
        let end = raw[1..].find(quote)? + 1;
        let rest = strip(&raw[end + 1..]);
        if !rest.is_empty() && !rest.starts_with('#') {
            return None;
        }
        if quote == '"' && raw[1..end].contains('\\') {
            return None; // YAML would read an escape this rule does not (round 9)
        }
        return Some((raw[1..end].to_string(), true));
    }
    let cut = raw.find(" #").or_else(|| raw.find("\t#"));
    let mut plain = strip(cut.map_or(raw, |at| &raw[..at]));
    if plain.starts_with('#') {
        plain = "";
    }
    if plain.chars().any(|c| "{}[],&*!|>%@`".contains(c)) || plain.starts_with(['-', '?', ':']) {
        return None;
    }
    Some((plain.to_string(), false))
}

/// `(key, rest)` of `key: rest`, or `None`.
fn key_line(line: &str) -> Option<(&str, &str)> {
    let body = strip(line);
    let colon = body.find(':')?;
    let key = body[..colon].trim_end_matches([' ', '\t']);
    let named = !key.is_empty()
        && key
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '.' || c == '-');
    let rest = &body[colon + 1..];
    if !named || rest.chars().next().is_some_and(|c| c != ' ' && c != '\t') {
        return None;
    }
    Some((key, rest))
}

fn blocks<'a>(lines: &[&'a str], key: &str) -> Vec<(&'a str, Vec<&'a str>)> {
    let mut found: Vec<(&'a str, Vec<&'a str>)> = Vec::new();
    let mut open = false;
    for line in lines {
        if skipped(line) {
            continue;
        }
        if is_top(line) {
            open = false;
            if let Some((name, rest)) = key_line(line) {
                if name == key {
                    found.push((rest, Vec::new()));
                    open = true;
                }
            }
        } else if open {
            if let Some(last) = found.last_mut() {
                last.1.push(line);
            }
        }
    }
    found
}

fn empty_head(rest: &str) -> bool {
    matches!(value(rest), Some((text, false)) if UNSET.contains(&text.as_str()))
}

/// Line breaks YAML knows besides `\n` (a `\r` before `\n` is dropped
/// first). A file with one could hide a key from this rule, so it reads as
/// nothing here: a problem for both parts (review round 7).
const OTHER_BREAKS: [char; 4] = ['\r', '\u{85}', '\u{2028}', '\u{2029}'];

/// `---` or `...`, alone or with a comment; or a `%` directive.
fn marker(line: &str) -> bool {
    if line.starts_with('%') {
        return true;
    }
    let Some(rest) = line
        .strip_prefix("---")
        .or_else(|| line.strip_prefix("..."))
    else {
        return false;
    };
    let trimmed = strip(rest);
    trimmed.is_empty() || (rest.starts_with([' ', '\t']) && trimmed.starts_with('#'))
}

/// Why the file's top level is not plain `key:` lines, or `None`. YAML can
/// hide a top-level `updates` in many forms (quoted, escaped, an explicit
/// `?` key, a flow root, an indented root, an indented root after `---`:
/// review rounds 5 to 7); the only top-level keys are lock, allow and
/// updates, so a top level of plain keys loses nothing, and anything else
/// turns automatic updates off.
fn top_level_problem(lines: &[&str]) -> Option<&'static str> {
    let mut under_key = false;
    for line in lines {
        if skipped(line) {
            continue;
        }
        if !is_top(line) {
            if !under_key {
                return Some("an indented line belongs under a plain key");
            }
            continue;
        }
        if marker(line) {
            under_key = false;
            continue;
        }
        if key_line(line).is_none() {
            return Some("every top-level line must be a plain key such as updates:");
        }
        under_key = true;
    }
    None
}

pub fn scan(text: &str) -> Scan {
    let lines = lines(text);
    if lines.iter().any(|line| line.contains(OTHER_BREAKS)) {
        let why = "the file breaks lines with something other than a newline".to_string();
        return Scan {
            updates_problem: Some(why.clone()),
            network_problem: Some(why),
            ..Scan::default()
        };
    }
    let (mut automatic, mut channel_pin, mut updates_problem) =
        match updates(&blocks(&lines, "updates")) {
            Ok((automatic, pin)) => (automatic, pin, None),
            Err(why) => (None, None, Some(why)),
        };
    if updates_problem.is_none() {
        if let Some(top) = top_level_problem(&lines) {
            automatic = None;
            channel_pin = None;
            updates_problem = Some(top.into());
        }
    }
    let (network, network_problem) = match network(&blocks(&lines, "lock")) {
        Ok(pins) => (pins, None),
        Err(why) => (BTreeMap::new(), Some(why)),
    };
    Scan {
        automatic,
        channel_pin,
        updates_problem,
        network,
        network_problem,
    }
}

type Updates = (Option<bool>, Option<String>);

fn updates(blocks: &[(&str, Vec<&str>)]) -> Result<Updates, String> {
    let Some((rest, body)) = blocks.first() else {
        return Ok((None, None));
    };
    if blocks.len() > 1 {
        return Err("updates: appears more than once".into());
    }
    if !empty_head(rest) {
        return Err("write updates: as indented lines".into());
    }
    let first = body.first().map_or("", |line| indent(line));
    let mut seen: BTreeMap<&str, (String, bool)> = BTreeMap::new();
    for line in body {
        let parsed = key_line(line);
        let known = parsed.is_some_and(|(k, _)| k == "automatic" || k == "channel_pin");
        if indent(line) != first || !known {
            return Err("updates: holds only automatic and channel_pin, one per line".into());
        }
        let (key, raw) = parsed.unwrap_or_default();
        match value(raw) {
            Some(found) if !seen.contains_key(key) => {
                seen.insert(key, found);
            }
            _ => return Err(format!("updates.{key} cannot be read")),
        }
    }
    let automatic = match seen.get("automatic") {
        None => None,
        Some((word, false)) if UNSET.contains(&word.as_str()) => None,
        Some((word, _)) => {
            let lower = word.to_lowercase();
            if TRUE.contains(&lower.as_str()) {
                Some(true)
            } else if FALSE.contains(&lower.as_str()) {
                Some(false)
            } else {
                return Err("updates.automatic must be true or false".into());
            }
        }
    };
    let pin = match seen.get("channel_pin") {
        None => None,
        Some((raw, false)) if UNSET.contains(&raw.as_str()) => None,
        Some((raw, true)) if is_pin(raw.strip_suffix(".x").unwrap_or(raw)) => {
            Some(raw.strip_suffix(".x").unwrap_or(raw).to_string())
        }
        Some(_) => {
            return Err("updates.channel_pin is a quoted release line such as \"0.5\"".into())
        }
    };
    Ok((automatic, pin))
}

fn is_pin(text: &str) -> bool {
    let digits = |part: &str| !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit());
    match text.split_once('.') {
        None => digits(text),
        Some((major, minor)) => digits(major) && digits(minor),
    }
}

type Pins = BTreeMap<String, Option<String>>;

/// `{}`, with or without a trailing comment.
fn flow_empty(raw: &str) -> bool {
    let cut = raw.find(" #").or_else(|| raw.find("\t#"));
    strip(cut.map_or(raw, |at| &raw[..at])) == "{}"
}

#[derive(PartialEq)]
enum After {
    Other,
    Leaf,
    Block,
}

/// The pinned network keys. After one, no line may continue it, nest under
/// it or be anything but another plain lock key: YAML would read a value
/// this rule cannot (review round 8).
fn network(blocks: &[(&str, Vec<&str>)]) -> Result<Pins, String> {
    let mut pins = Pins::new();
    let [(rest, body)] = blocks else {
        return Ok(pins); // none, or several (the daemon's reader refuses those)
    };
    if !empty_head(rest) {
        return Ok(pins); // a flow lock: the daemon compares and refuses network keys
    }
    let base = body.first().map_or("", |line| indent(line));
    let mut state = After::Other;
    let mut child: Option<&str> = None;
    for line in body {
        let here = indent(line);
        let parsed = key_line(line);
        if here == base {
            // Under a mapping every line at this indent is a key; anything
            // else (a | block, a list) means YAML reads lock otherwise.
            let Some((name, raw)) = parsed else {
                return Err("lock: holds a line that is not a key".into());
            };
            state = After::Other;
            child = None;
            if name == "network" {
                if flow_empty(raw) {
                    continue; // an empty map pins nothing (review round 7)
                }
                if !empty_head(raw) {
                    return Err("write network locks as lines".into());
                }
                state = After::Block;
            } else if let Some(key) = name.strip_prefix("network.") {
                if !NETWORK.contains(&key) || !pin_value(&mut pins, key, raw) {
                    return Err(format!("lock.{name} cannot be read"));
                }
                state = After::Leaf;
            }
        } else if state == After::Leaf || (state == After::Block && here.len() <= base.len()) {
            return Err("a network lock continues on another line".into());
        } else if state == After::Block {
            let at = *child.get_or_insert(here);
            let Some((key, raw)) = parsed.filter(|(key, _)| here == at && NETWORK.contains(key))
            else {
                return Err("lock.network holds only proxy and ca_file, one per line".into());
            };
            if !pin_value(&mut pins, key, raw) {
                return Err(format!("lock.network.{key} cannot be read"));
            }
        }
    }
    Ok(pins)
}

fn pin_value(pins: &mut Pins, key: &str, raw: &str) -> bool {
    match value(raw) {
        Some((text, quoted)) if !pins.contains_key(key) => {
            // Empty means none, as the daemon reads it, quoted or not (round 5).
            let unset = text.is_empty() || (!quoted && UNSET.contains(&text.as_str()));
            pins.insert(key.to_string(), if unset { None } else { Some(text) });
            true
        }
        _ => false,
    }
}
