//! Undo and Redo in the Edit menu on Linux (TD-5407, PKG-06).
//!
//! Tauri's predefined Undo and Redo items are not supported on Linux (muda
//! drops them), and WebKitGTK binds no Ctrl+Z for web content. On Linux the
//! Edit menu carries its own two items instead; choosing one, or pressing
//! its accelerator, sends an `edit-command` event that the window's own
//! field history answers (`ui/src/lib/field-undo.ts`). Other platforms keep
//! the predefined items, which the OS handles.

/// The menu ids of the two items.
pub const UNDO_ID: &str = "edit-undo";
pub const REDO_ID: &str = "edit-redo";

/// The event the window listens for, with "undo" or "redo".
pub const EVENT: &str = "edit-command";

/// The command a menu id names, or `None` for any other item.
pub fn command_for(id: &str) -> Option<&'static str> {
    match id {
        UNDO_ID => Some("undo"),
        REDO_ID => Some("redo"),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_two_items_name_their_commands_and_nothing_else_does() {
        assert_eq!(command_for(UNDO_ID), Some("undo"));
        assert_eq!(command_for(REDO_ID), Some("redo"));
        assert_eq!(command_for("quit-tst-desk"), None);
        assert_eq!(command_for(""), None);
    }
}
