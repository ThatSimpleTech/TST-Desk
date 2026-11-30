use super::*;

const PATH: &str = "/etc/tst-desk/policy.yaml";

fn managed(updates: UpdatePolicy) -> Managed {
    Managed {
        path: PathBuf::from(PATH),
        updates,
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

#[test]
fn a_null_value_is_unset_as_the_daemon_reads_it() {
    assert_eq!(parse("updates:\n  automatic: null\n"), UpdatePolicy::None);
    assert_eq!(
        parse("updates:\n  automatic: false\n  channel_pin: null\n"),
        set(Some(false), None)
    );
}

#[test]
fn a_file_with_nothing_about_updates_changes_nothing() {
    for text in [
        "",
        "# only a comment\n",
        "{}\n",
        "lock: {}\nallow:\n  anything: [1]\n",
        "updates:\n",
        "updates: null\n",
        "updates: {}\n",
    ] {
        assert_eq!(parse(text), UpdatePolicy::None, "{text:?}");
    }
}

#[test]
fn both_update_keys_are_read() {
    let text = "lock: {}\nupdates:\n  automatic: false\n  channel_pin: \"0.5\"\n";
    assert_eq!(parse(text), set(Some(false), Some("0.5")));
    assert_eq!(parse("updates: {automatic: true}\n"), set(Some(true), None));
}

#[test]
fn each_shape_rule_breaks_the_file() {
    for (text, says) in [
        ("updates: [", "not valid YAML"),
        ("- updates\n", "not a mapping"),
        ("just words\n", "not a mapping"),
        ("update: {}\n", "unknown key `update`"),
        ("1: {}\n", "unknown key `1`"),
        ("lock: true\n", "`lock` must be a mapping"),
        ("lock:\n", "`lock` must be a mapping"),
        ("allow: [a]\n", "`allow` must be a mapping"),
        ("updates: false\n", "`updates` must be a mapping"),
        ("updates: {auto: true}\n", "unknown key `updates.auto`"),
        ("updates: {2: true}\n", "unknown key `updates.2`"),
    ] {
        let reason = broken(text);
        assert!(reason.contains(says), "{text:?}: {reason}");
    }
}

#[test]
fn the_daemon_bool_spellings_are_accepted() {
    for (word, on) in [
        ("off", false),
        ("f", false),
        ("false", false),
        ("n", false),
        ("no", false),
        ("on", true),
        ("t", true),
        ("true", true),
        ("y", true),
        ("yes", true),
    ] {
        for spelled in [word.to_string(), word.to_ascii_uppercase()] {
            let quoted = format!("updates: {{automatic: \"{spelled}\"}}\n");
            assert_eq!(parse(&quoted), set(Some(on), None), "{quoted}");
            let bare = format!("updates: {{automatic: {spelled}}}\n");
            assert_eq!(parse(&bare), set(Some(on), None), "{bare}");
        }
    }
    for refused in [
        "0", "1", "\"1\"", "0o1", "0b1", "1_", "2", "-1", "1.0", "\"\"", "\" on\"", "never",
        "[true]",
    ] {
        let reason = broken(&format!("updates: {{automatic: {refused}}}\n"));
        assert!(reason.contains("true or false"), "{refused}: {reason}");
    }
}

#[test]
fn a_pin_is_a_quoted_major_or_minor_line() {
    for (raw, pin) in [
        ("\"0\"", "0"),
        ("\"1.x\"", "1"),
        ("\"0.5\"", "0.5"),
        ("\"0.5.x\"", "0.5"),
        ("0.5.x", "0.5"),
        ("'0.10'", "0.10"),
    ] {
        let text = format!("updates: {{channel_pin: {raw}}}\n");
        assert_eq!(parse(&text), set(None, Some(pin)), "{raw}");
    }
    for raw in [
        "0.5",
        "1",
        "true",
        "\"\"",
        "\".x\"",
        "\"0.\"",
        "\"0.5.1\"",
        "\"0.5.1.x\"",
        "\"v0.5\"",
        "\"0.5.*\"",
        "\" 0.5\"",
        "\"0.x.x\"",
    ] {
        let reason = broken(&format!("updates: {{channel_pin: {raw}}}\n"));
        assert!(reason.contains("quoted version"), "{raw}: {reason}");
    }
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

#[test]
fn forms_the_daemon_refuses_are_refused_here_too() {
    // Review round 3: both readers must judge an odd file alike.
    for text in [
        "updates:\n  automatic: !!bool no\n",
        "lock:\n  x: !foo 1\n",
        "updates: {automatic: true}\n---\nlock: {}\n",
        "updates: {automatic: true}\n...\nlock: {}\n",
        "updates: {automatic: true}\n---\n",
    ] {
        assert!(matches!(parse(text), UpdatePolicy::Broken(_)), "{text:?}");
    }
    // A key under lock is the daemon's to judge: updates: still reads here,
    // as it does there for a file broken only by a lock.
    assert_eq!(
        parse("lock:\n  1: x\nupdates: {automatic: false}\n"),
        set(Some(false), None)
    );
    assert_eq!(
        parse("---\nupdates: {automatic: true}\n"),
        set(Some(true), None)
    );
    assert_eq!(
        parse("updates: {automatic: true}\n...\n# end\n"),
        set(Some(true), None)
    );
    // A date-like value under lock is the daemon's business, as text.
    assert_eq!(
        parse("lock:\n  sandbox.default: 2024-13-45\nupdates:\n  automatic: true\n"),
        set(Some(true), None)
    );
}
