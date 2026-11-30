use super::*;

const PATH: &str = "/etc/tst-desk/policy.yaml";

fn managed(updates: UpdatePolicy) -> Managed {
    Managed {
        path: PathBuf::from(PATH),
        updates,
        network: BTreeMap::new(),
    }
}

fn set(automatic: Option<bool>, pin: Option<&str>) -> UpdatePolicy {
    UpdatePolicy::Set {
        automatic,
        channel_pin: pin.map(String::from),
    }
}

fn broken(text: &str) -> String {
    match parse(text) {
        UpdatePolicy::Broken(reason) => reason,
        other => panic!("{text:?} should be broken, got {other:?}"),
    }
}

fn release(version: &str) -> Release {
    Release {
        version: version.into(),
        html_url: String::new(),
        assets: Vec::new(),
    }
}

/// One fixture for both readers: the daemon's tests run the same cases
/// (core/tests/test_managed_scan.py), so the two cannot drift (TD-5419).
const CASES: &str = include_str!("../../../core/tests/fixtures/managed_scan_cases.txt");

fn decode(text: &str) -> String {
    [
        ("\\t", "\t"),
        ("\\r", "\r"),
        ("\\ufeff", "\u{feff}"),
        ("\\u0085", "\u{85}"),
        ("\\u2028", "\u{2028}"),
    ]
    .iter()
    .fold(text.to_string(), |acc, (escape, char)| {
        acc.replace(escape, char)
    })
}

fn cases() -> Vec<(String, String, serde_json::Value)> {
    let mut found = Vec::new();
    let (mut name, mut body, mut expecting): (Option<String>, Vec<&str>, bool) =
        (None, Vec::new(), false);
    for line in CASES.split('\n') {
        if let Some(named) = line.strip_prefix("=== ") {
            name = Some(named.to_string());
            body.clear();
            expecting = false;
        } else if name.is_none() {
            continue;
        } else if line == "--- expect" {
            expecting = true;
        } else if expecting {
            let text = if body.is_empty() {
                String::new()
            } else {
                decode(&(body.join("\n") + "\n"))
            };
            let want = serde_json::from_str(line).expect("each expect line is JSON");
            found.push((name.take().unwrap_or_default(), text, want));
            expecting = false;
        } else {
            body.push(line);
        }
    }
    found
}

#[test]
fn every_shared_case_reads_as_the_daemon_reads_it() {
    let all = cases();
    assert_eq!(all.len(), 33, "the daemon's test counts the same cases");
    for (name, text, want) in all {
        let got = super::super::managed_scan::scan(&text);
        assert_eq!(got.automatic, want["automatic"].as_bool(), "{name}");
        assert_eq!(
            got.channel_pin.as_deref(),
            want["channel_pin"].as_str(),
            "{name}"
        );
        assert_eq!(
            got.updates_problem.is_some(),
            want["updates_problem"].as_bool().unwrap_or(false),
            "{name}: {:?}",
            got.updates_problem
        );
        let network: BTreeMap<String, Option<String>> = want["network"]
            .as_object()
            .map(|map| {
                map.iter()
                    .map(|(k, v)| (k.clone(), v.as_str().map(String::from)))
                    .collect()
            })
            .unwrap_or_default();
        assert_eq!(got.network, network, "{name}");
        assert_eq!(
            got.network_problem.is_some(),
            want["network_problem"].as_bool().unwrap_or(false),
            "{name}"
        );
    }
}

#[test]
fn the_updates_block_decides() {
    assert_eq!(parse(""), UpdatePolicy::None);
    assert_eq!(
        parse("updates:\n  automatic: false\n  channel_pin: \"0.5.x\"\n"),
        set(Some(false), Some("0.5"))
    );
    assert!(broken("updates: {automatic: true}\n").contains("indented lines"));
    assert!(broken("updates:\n  automatic: sometimes\n").contains("true or false"));
}

#[test]
fn a_version_is_on_the_line_by_whole_components() {
    for version in ["0.5.0", "0.5.14", "0.5"] {
        assert!(on_line(version, "0.5"), "{version}");
    }
    for version in ["0.6.0", "0.50.1", "0.4.9", "1.5.0", "0"] {
        assert!(!on_line(version, "0.5"), "{version}");
    }
    assert!(on_line("1.9.3", "1"));
    assert!(!on_line("10.0.0", "1"));
}

#[test]
fn only_the_pinned_line_is_offered() {
    let releases = ["0.5.2", "0.6.0", "0.5.14", "0.50.1"].map(release);
    let pick = |pin| plan::newest(&releases, pin).map(|r| r.version.as_str());
    assert_eq!(pick(Some("0.5")), Some("0.5.14"));
    assert_eq!(pick(None), Some("0.50.1"));
    assert_eq!(pick(Some("2")), None);

    let pinned = managed(set(None, Some("0.5")));
    assert!(pinned.holds_back(&releases, "0.5.14"));
    // Nothing off the line is newer, so the pin is not what stops anything.
    assert!(!pinned.holds_back(&releases, "0.50.1"));
    assert!(!pinned.holds_back(&releases[..1], "0.5.1"));
    assert!(!managed(UpdatePolicy::None).holds_back(&releases, "0.5.14"));
    assert!(plan::held_detail("0.5").contains("keeps this computer on 0.5.x"));
}

#[test]
fn the_background_check_follows_the_policy() {
    for stored in [true, false] {
        for unchanged in [
            UpdatePolicy::None,
            UpdatePolicy::Ignored("not root".into()),
            set(None, Some("0.5")),
        ] {
            assert_eq!(managed(unchanged).automatic(stored), stored);
        }
        assert!(managed(set(Some(true), None)).automatic(stored));
        assert!(!managed(set(Some(false), None)).automatic(stored));
        assert!(!managed(UpdatePolicy::Broken("bad".into())).automatic(stored));
    }
}

#[test]
fn a_managed_toggle_is_refused_and_stores_nothing() {
    let dir = std::env::temp_dir().join(format!("tst-desk-managed-pref-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    for value in [true, false] {
        let err = managed(set(Some(value), None))
            .store_preference(&dir, !value)
            .unwrap_err();
        assert_eq!(err, format!("Managed by your organisation ({PATH})"));
    }
    let err = managed(UpdatePolicy::Broken("bad".into()))
        .store_preference(&dir, true)
        .unwrap_err();
    assert!(err.contains(PATH) && err.contains("could not be read: bad"));
    assert!(!dir.exists());

    for free in [
        UpdatePolicy::None,
        UpdatePolicy::Ignored("not root".into()),
        set(None, Some("0.5")),
    ] {
        managed(free).store_preference(&dir, false).unwrap();
        assert!(!plan::load_automatic(&dir));
        std::fs::remove_dir_all(&dir).unwrap();
    }
}

#[test]
fn installs_are_refused_when_broken_or_off_the_line() {
    let refusal = managed(UpdatePolicy::Broken("it is not a mapping".into()))
        .install_refusal("0.5.1")
        .unwrap();
    assert!(refusal.contains("organisation's policy file"), "{refusal}");
    assert!(refusal.contains(PATH), "{refusal}");
    assert!(refusal.contains("could not be read: it is not a mapping"));

    let pinned = managed(set(None, Some("0.5")));
    assert_eq!(pinned.broken_refusal(), None);
    assert_eq!(pinned.install_refusal("0.5.9"), None);
    let off = pinned.install_refusal("0.6.0").unwrap();
    assert!(off.contains("keeps this computer on 0.5.x"), "{off}");

    for free in [UpdatePolicy::None, UpdatePolicy::Ignored("x".into())] {
        assert_eq!(managed(free).install_refusal("9.0.0"), None);
    }
}

#[cfg(unix)]
mod trust {
    use super::*;
    use std::os::unix::fs::{symlink, PermissionsExt};

    /// Root's own files pass the ownership rule, so these cases need a
    /// user who is not root.
    fn is_root() -> bool {
        // SAFETY: takes no arguments and cannot fail.
        unsafe { libc::geteuid() == 0 }
    }

    fn scratch(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("tst-desk-policy-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn ignored(path: &Path) -> String {
        match read_at(path) {
            UpdatePolicy::Ignored(reason) => reason,
            other => panic!("{} should be ignored, got {other:?}", path.display()),
        }
    }

    #[test]
    fn only_a_root_file_nobody_else_can_write_is_trusted() {
        assert_eq!(unix_distrust(0, 0o100644, false), None);
        assert_eq!(unix_distrust(0, 0o100444, false), None);
        let owner = unix_distrust(1000, 0o100644, false).unwrap();
        assert!(owner.contains("owned by root"));
        for mode in [0o100664, 0o100646, 0o100622] {
            let reason = unix_distrust(0, mode, false).unwrap();
            assert!(reason.contains("group or other"), "{mode:o}: {reason}");
        }
        let reason = unix_distrust(0, 0o100644, true).unwrap();
        assert!(reason.contains("this user can write"), "{reason}");
    }

    #[test]
    fn no_file_is_no_policy() {
        let dir = scratch("absent");
        assert_eq!(read_at(&dir.join("policy.yaml")), UpdatePolicy::None);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_users_own_file_is_ignored() {
        if is_root() {
            return;
        }
        let dir = scratch("own");
        let path = dir.join("policy.yaml");
        std::fs::write(&path, "updates: {automatic: false}\n").unwrap();
        // Read-only does not make it the organisation's file.
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o444)).unwrap();
        let reason = ignored(&path);
        assert!(reason.contains("owned by root"), "{reason}");
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_users_own_symlink_is_ignored_even_to_a_root_file() {
        if is_root() {
            return;
        }
        let dir = scratch("link");
        let path = dir.join("policy.yaml");
        symlink("/etc/hosts", &path).unwrap();
        let reason = ignored(&path);
        assert!(reason.contains("symlink"), "{reason}");
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_directory_is_ignored() {
        let dir = scratch("dir");
        assert!(ignored(&dir).contains("not a regular file"));
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
