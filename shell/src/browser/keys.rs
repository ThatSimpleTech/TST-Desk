//! Named keys and typed characters as macOS key events (TD-5471).

/// Named keys: the macOS virtual key code and the characters AppKit sends.
const KEYS: &[(&str, u16, &str)] = &[
    ("Enter", 36, "\r"),
    ("Tab", 48, "\t"),
    ("Escape", 53, "\u{1b}"),
    ("Backspace", 51, "\u{7f}"),
    ("Delete", 117, "\u{f728}"),
    ("ArrowUp", 126, "\u{f700}"),
    ("ArrowDown", 125, "\u{f701}"),
    ("ArrowLeft", 123, "\u{f702}"),
    ("ArrowRight", 124, "\u{f703}"),
    ("Home", 115, "\u{f729}"),
    ("End", 119, "\u{f72b}"),
    ("PageUp", 116, "\u{f72c}"),
    ("PageDown", 121, "\u{f72d}"),
    ("Space", 49, " "),
];

pub const KEY_NAMES: &[&str] = &[
    "Enter",
    "Tab",
    "Escape",
    "Backspace",
    "Delete",
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "Home",
    "End",
    "PageUp",
    "PageDown",
    "Space",
];

/// `(key code, characters)` for a named key.
pub fn key_code(name: &str) -> Option<(u16, &'static str)> {
    KEYS.iter()
        .find(|(n, _, _)| *n == name)
        .map(|(_, code, chars)| (*code, *chars))
}

/// The US-layout key a typed character sits on, so a page reading the key
/// (`event.code`) sees the right one. Characters off the table use 0; the
/// character itself still arrives.
pub fn char_key_code(c: char) -> u16 {
    const ROW: &[(char, u16)] = &[
        ('a', 0),
        ('s', 1),
        ('d', 2),
        ('f', 3),
        ('h', 4),
        ('g', 5),
        ('z', 6),
        ('x', 7),
        ('c', 8),
        ('v', 9),
        ('b', 11),
        ('q', 12),
        ('w', 13),
        ('e', 14),
        ('r', 15),
        ('y', 16),
        ('t', 17),
        ('1', 18),
        ('2', 19),
        ('3', 20),
        ('4', 21),
        ('6', 22),
        ('5', 23),
        ('=', 24),
        ('9', 25),
        ('7', 26),
        ('-', 27),
        ('8', 28),
        ('0', 29),
        (']', 30),
        ('o', 31),
        ('u', 32),
        ('[', 33),
        ('i', 34),
        ('p', 35),
        ('l', 37),
        ('j', 38),
        ('\'', 39),
        ('k', 40),
        (';', 41),
        ('\\', 42),
        (',', 43),
        ('/', 44),
        ('n', 45),
        ('m', 46),
        ('.', 47),
        (' ', 49),
        ('`', 50),
    ];
    let lower = c.to_ascii_lowercase();
    ROW.iter()
        .find(|(k, _)| *k == lower)
        .map_or(0, |(_, code)| *code)
}

/// A typed character that is really a key: a newline presses Enter, a tab Tab.
pub fn char_as_key(c: char) -> Option<&'static str> {
    match c {
        '\n' | '\r' => Some("Enter"),
        '\t' => Some("Tab"),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn named_keys_and_typed_keys() {
        assert_eq!(key_code("Enter"), Some((36, "\r")));
        assert_eq!(key_code("enter"), None);
        assert_eq!(KEYS.len(), KEY_NAMES.len());
        for name in KEY_NAMES {
            assert!(key_code(name).is_some(), "{name}");
        }
        assert_eq!(char_as_key('\n'), Some("Enter"));
        assert_eq!(char_as_key('a'), None);
        assert_eq!(char_key_code('h'), 4);
        assert_eq!(char_key_code('H'), 4);
        assert_eq!(char_key_code('a'), 0);
        assert_eq!(char_key_code('é'), 0);
        assert_eq!(char_key_code(' '), 49);
    }
}
