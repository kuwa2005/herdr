//! Tracks unsent human input ("drafts") per pane.
//!
//! herdr writes API input (`agent prompt`, queued agent input) into the same
//! input line the user types into. When the user is midway through typing, an
//! API prompt would be appended to their text and submitted together. The
//! server sees every human keystroke before it reaches the pane, so it records
//! here whether typed input is still unsent.
//!
//! A draft starts with any human text, paste, or editing key, and ends when
//! the user presses Enter (without Shift/Alt), when the agent starts working
//! (the input was submitted by some other path), or when no key has been typed
//! for the configured timeout (the user walked away; `advanced.draft_timeout_secs`).
//! Navigation keys and key releases do not change it.

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::OnceLock;
use std::time::{Duration, Instant};

use crossterm::event::{KeyCode, KeyEvent, KeyEventKind, KeyModifiers};

fn base() -> Instant {
    static BASE: OnceLock<Instant> = OnceLock::new();
    // Start a day back so timestamps never saturate at zero (tests backdate edits).
    *BASE.get_or_init(|| {
        let now = Instant::now();
        now.checked_sub(Duration::from_secs(86_400)).unwrap_or(now)
    })
}

fn now_ms() -> u64 {
    base().elapsed().as_millis() as u64
}

/// What one human key does to the draft.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum KeyEffect {
    /// Typing or editing: the input line now holds (or may hold) unsent text.
    Edit,
    /// Submit: the input line was sent.
    Submit,
    /// No change (navigation, releases, modifier-only keys).
    None,
}

pub fn classify_key(key: &KeyEvent) -> KeyEffect {
    if key.kind == KeyEventKind::Release {
        return KeyEffect::None;
    }
    let mods = key.modifiers;
    match key.code {
        KeyCode::Enter => {
            if mods.intersects(KeyModifiers::SHIFT | KeyModifiers::ALT) {
                // Shift+Enter / Alt+Enter insert a newline in agent TUIs.
                KeyEffect::Edit
            } else {
                KeyEffect::Submit
            }
        }
        KeyCode::Char(_) => {
            if mods.intersects(KeyModifiers::CONTROL | KeyModifiers::SUPER) {
                // Ctrl/Cmd chords are commands, not text. They neither start nor
                // end a draft (Ctrl+C's meaning differs between agents).
                KeyEffect::None
            } else {
                KeyEffect::Edit
            }
        }
        KeyCode::Backspace | KeyCode::Delete | KeyCode::Tab | KeyCode::BackTab => KeyEffect::Edit,
        _ => KeyEffect::None,
    }
}

/// Classifies raw bytes from a terminal attach client (no key events there).
pub fn classify_bytes(bytes: &[u8]) -> KeyEffect {
    if bytes.is_empty() {
        return KeyEffect::None;
    }
    if bytes.ends_with(b"\r") || bytes.ends_with(b"\n") {
        return KeyEffect::Submit;
    }
    if bytes[0] == 0x1b {
        // Escape sequences (arrows, function keys, focus, mouse) are not text.
        return KeyEffect::None;
    }
    if bytes.iter().all(|b| *b < 0x20 && *b != b'\t' && *b != 0x08) {
        return KeyEffect::None;
    }
    KeyEffect::Edit
}

#[derive(Debug, Default)]
pub struct DraftState {
    dirty: AtomicBool,
    /// Milliseconds since the process base when the last human edit happened.
    last_edit_ms: AtomicU64,
}

impl DraftState {
    pub fn note(&self, effect: KeyEffect) {
        match effect {
            KeyEffect::Edit => {
                self.last_edit_ms.store(now_ms(), Ordering::Relaxed);
                self.dirty.store(true, Ordering::Release);
            }
            KeyEffect::Submit => self.clear(),
            KeyEffect::None => {}
        }
    }

    pub fn note_key(&self, key: &KeyEvent) {
        self.note(classify_key(key));
    }

    pub fn note_text(&self, text: &str) {
        if !text.is_empty() {
            self.note(KeyEffect::Edit);
        }
    }

    pub fn note_bytes(&self, bytes: &[u8]) {
        self.note(classify_bytes(bytes));
    }

    pub fn clear(&self) {
        self.dirty.store(false, Ordering::Release);
    }

    /// Whether unsent human input is still in the pane, within `timeout` of the
    /// last edit. A zero timeout disables draft protection.
    pub fn is_drafting(&self, timeout: Duration) -> bool {
        if timeout.is_zero() || !self.dirty.load(Ordering::Acquire) {
            return false;
        }
        let since = now_ms().saturating_sub(self.last_edit_ms.load(Ordering::Relaxed));
        since < timeout.as_millis() as u64
    }

    /// Milliseconds since the last human edit while a draft is open.
    #[cfg(test)]
    pub fn idle_ms(&self) -> Option<u64> {
        self.dirty
            .load(Ordering::Acquire)
            .then(|| now_ms().saturating_sub(self.last_edit_ms.load(Ordering::Relaxed)))
    }

    #[cfg(test)]
    pub fn backdate_for_test(&self, ms: u64) {
        let now = now_ms();
        self.last_edit_ms
            .store(now.saturating_sub(ms), Ordering::Relaxed);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(code: KeyCode, mods: KeyModifiers) -> KeyEvent {
        KeyEvent::new(code, mods)
    }

    #[test]
    fn typing_starts_and_enter_ends_a_draft() {
        let d = DraftState::default();
        let t = Duration::from_secs(60);
        assert!(!d.is_drafting(t));
        d.note_key(&key(KeyCode::Char('a'), KeyModifiers::NONE));
        assert!(d.is_drafting(t));
        d.note_key(&key(KeyCode::Enter, KeyModifiers::SHIFT));
        assert!(d.is_drafting(t), "shift+enter is a newline, not a submit");
        d.note_key(&key(KeyCode::Left, KeyModifiers::NONE));
        assert!(d.is_drafting(t), "navigation keeps the draft");
        d.note_key(&key(KeyCode::Char('c'), KeyModifiers::CONTROL));
        assert!(d.is_drafting(t), "ctrl chords do not end the draft");
        d.note_key(&key(KeyCode::Enter, KeyModifiers::NONE));
        assert!(!d.is_drafting(t));
    }

    #[test]
    fn navigation_and_releases_do_not_start_a_draft() {
        let d = DraftState::default();
        let t = Duration::from_secs(60);
        d.note_key(&key(KeyCode::Up, KeyModifiers::NONE));
        d.note_key(&key(KeyCode::Char('l'), KeyModifiers::CONTROL));
        let mut release = key(KeyCode::Char('a'), KeyModifiers::NONE);
        release.kind = KeyEventKind::Release;
        d.note_key(&release);
        assert!(!d.is_drafting(t));
    }

    #[test]
    fn text_paste_and_bytes() {
        let d = DraftState::default();
        let t = Duration::from_secs(60);
        d.note_text("");
        assert!(!d.is_drafting(t));
        d.note_text("にほんご");
        assert!(d.is_drafting(t));
        d.note_bytes(b"\r");
        assert!(!d.is_drafting(t));
        d.note_bytes(b"\x1b[A");
        assert!(!d.is_drafting(t));
        d.note_bytes(b"hello");
        assert!(d.is_drafting(t));
        d.note_bytes(b"world\r");
        assert!(!d.is_drafting(t));
    }

    #[test]
    fn a_draft_expires_after_the_timeout_and_zero_disables() {
        let d = DraftState::default();
        d.note(KeyEffect::Edit);
        assert!(d.is_drafting(Duration::from_secs(60)));
        assert!(!d.is_drafting(Duration::ZERO));
        d.backdate_for_test(61_000);
        assert!(!d.is_drafting(Duration::from_secs(60)));
        assert!(d.idle_ms().unwrap() >= 61_000);
        d.clear();
        assert_eq!(d.idle_ms(), None);
    }
}
