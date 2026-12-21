//! Tracks unsent human input ("drafts") per pane.
//!
//! herdr writes API input (`agent prompt`, queued agent input) into the same
//! input line the user types into. When the user is midway through typing, an
//! API prompt would be appended to their text and submitted together. The
//! server sees every human keystroke before it reaches the pane, so it records
//! here whether typed input is still unsent.
//!
//! A draft starts with human text, paste, editing keys, or history recall
//! (Up/Down), and ends when the user presses Enter (without Shift/Alt) or when
//! the agent starts working shortly after a submit (by the user or the API).
//! By default a draft never expires: a user who walks away with half a sentence
//! keeps it, and queued input waits. `advanced.draft_timeout_secs` > 0 lets a
//! draft expire; after that, queued input is typed after whatever is left.
//!
//! Limits: text still being composed in the host terminal's IME is invisible
//! to herdr until committed. Clearing the line with Ctrl+U / Esc is not seen
//! (pressing Enter on the empty line ends the draft).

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
            if mods.contains(KeyModifiers::CONTROL | KeyModifiers::ALT) {
                // AltGr arrives as Ctrl+Alt on some platforms: it types text.
                KeyEffect::Edit
            } else if mods.intersects(KeyModifiers::CONTROL | KeyModifiers::SUPER) {
                // Ctrl/Cmd chords are commands, not text. They neither start nor
                // end a draft (Ctrl+C's meaning differs between agents).
                KeyEffect::None
            } else {
                KeyEffect::Edit
            }
        }
        KeyCode::Backspace | KeyCode::Delete | KeyCode::Tab | KeyCode::BackTab => KeyEffect::Edit,
        // Up/Down recall earlier prompts into the input line in agent TUIs.
        KeyCode::Up | KeyCode::Down if mods.is_empty() => KeyEffect::Edit,
        _ => KeyEffect::None,
    }
}

/// Classifies raw bytes from a terminal attach client (no key events there).
pub fn classify_bytes(bytes: &[u8]) -> KeyEffect {
    if bytes.is_empty() {
        return KeyEffect::None;
    }
    if bytes[0] == 0x1b {
        return classify_escape(bytes);
    }
    if bytes.ends_with(b"\r") {
        return KeyEffect::Submit;
    }
    // Ctrl+J (\n) inserts a newline in agent TUIs; it does not submit.
    if bytes
        .iter()
        .all(|b| *b < 0x20 && !matches!(*b, b'\t' | b'\n' | 0x08))
    {
        return KeyEffect::None;
    }
    KeyEffect::Edit
}

fn classify_escape(bytes: &[u8]) -> KeyEffect {
    let rest = &bytes[1..];
    if rest.starts_with(b"[200~") {
        // Bracketed paste (possibly split across reads).
        return KeyEffect::Edit;
    }
    if matches!(rest, b"[A" | b"[B" | b"OA" | b"OB") {
        return KeyEffect::Edit;
    }
    if rest.len() == 1 && rest[0] >= 0x20 && rest[0] != 0x7f && rest[0] != b'[' && rest[0] != b'O' {
        // Alt+character.
        return KeyEffect::Edit;
    }
    // kitty keyboard protocol: ESC [ code[:alt...] [; mods[:event]] u
    if let Some(body) = rest.strip_prefix(b"[").and_then(|b| b.strip_suffix(b"u")) {
        let text = std::str::from_utf8(body).unwrap_or("");
        let mut fields = text.split(';');
        let code: u32 = fields
            .next()
            .and_then(|f| f.split(':').next())
            .and_then(|c| c.parse().ok())
            .unwrap_or(0);
        let mut mod_field = fields.next().unwrap_or("1").split(':');
        let mods = mod_field
            .next()
            .and_then(|m| m.parse::<u32>().ok())
            .unwrap_or(1)
            .saturating_sub(1);
        let event = mod_field
            .next()
            .and_then(|e| e.parse::<u32>().ok())
            .unwrap_or(1);
        if event == 3 {
            return KeyEffect::None; // release
        }
        let (shift, alt, ctrl) = (mods & 1 != 0, mods & 2 != 0, mods & 4 != 0);
        return match code {
            // kitty functional keys (modifiers alone, locks, media) are private-use codes.
            57344..=63743 => KeyEffect::None,
            13 if !(shift || alt) => KeyEffect::Submit,
            13 | 8 | 9 | 127 => KeyEffect::Edit,
            c if c >= 32 && (!ctrl || alt) => KeyEffect::Edit,
            _ => KeyEffect::None,
        };
    }
    KeyEffect::None
}

/// How soon after a submit a working agent proves the line was sent.
const SUBMIT_TO_WORK_WINDOW_MS: u64 = 15_000;

#[derive(Debug, Default)]
pub struct DraftState {
    dirty: AtomicBool,
    /// Milliseconds since the process base when the last human edit happened.
    last_edit_ms: AtomicU64,
    /// Milliseconds since the process base of the last submit (human Enter or API).
    last_submit_ms: AtomicU64,
}

impl DraftState {
    pub fn note(&self, effect: KeyEffect) {
        match effect {
            KeyEffect::Edit => {
                self.last_edit_ms.store(now_ms(), Ordering::Relaxed);
                self.dirty.store(true, Ordering::Release);
            }
            KeyEffect::Submit => {
                self.last_submit_ms.store(now_ms(), Ordering::Relaxed);
                self.clear();
            }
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

    /// herdr typed input and pressed Enter for an API caller.
    pub fn note_api_submit(&self) {
        self.last_submit_ms.store(now_ms(), Ordering::Relaxed);
    }

    /// The agent started working. Ends the draft only if a submit happened just
    /// before; an agent that starts on its own (background work, hooks, a
    /// detection flicker) leaves the user's unsent text protected.
    pub fn clear_after_submit(&self) -> bool {
        let last = self.last_submit_ms.load(Ordering::Relaxed);
        // Text typed after that submit (the next message, started while the
        // agent had not yet shown work) is a new draft and stays protected.
        let edited_since = self.last_edit_ms.load(Ordering::Relaxed) > last;
        if last != 0 && !edited_since && now_ms().saturating_sub(last) < SUBMIT_TO_WORK_WINDOW_MS {
            self.clear();
            true
        } else {
            false
        }
    }

    /// Whether unsent human input is still in the pane. A zero `timeout` means
    /// drafts never expire; otherwise a draft lapses `timeout` after the last edit.
    pub fn is_drafting(&self, timeout: Duration) -> bool {
        if !self.dirty.load(Ordering::Acquire) {
            return false;
        }
        if timeout.is_zero() {
            return true;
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
        d.note_key(&key(KeyCode::Left, KeyModifiers::NONE));
        d.note_key(&key(KeyCode::PageUp, KeyModifiers::NONE));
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
        d.note_bytes(b"\x1b[D");
        assert!(!d.is_drafting(t), "left arrow is navigation");
        d.note_bytes(b"hello");
        assert!(d.is_drafting(t));
        d.note_bytes(b"world\r");
        assert!(!d.is_drafting(t));
    }

    #[test]
    fn attach_bytes_cover_newlines_history_alt_paste_and_kitty_keys() {
        assert_eq!(
            classify_bytes(b"\n"),
            KeyEffect::Edit,
            "ctrl+j is a newline"
        );
        assert_eq!(classify_bytes(b"\r"), KeyEffect::Submit);
        assert_eq!(
            classify_bytes(b"\x1b[A"),
            KeyEffect::Edit,
            "up recalls history"
        );
        assert_eq!(classify_bytes(b"\x1bOB"), KeyEffect::Edit);
        assert_eq!(classify_bytes(b"\x1b[C"), KeyEffect::None, "right arrow");
        assert_eq!(classify_bytes(b"\x1bx"), KeyEffect::Edit, "alt+x");
        assert_eq!(classify_bytes(b"\x1b[200~partial"), KeyEffect::Edit);
        assert_eq!(classify_bytes(b"\x1b[97u"), KeyEffect::Edit, "kitty 'a'");
        assert_eq!(
            classify_bytes(b"\x1b[97;5u"),
            KeyEffect::None,
            "kitty ctrl+a"
        );
        assert_eq!(
            classify_bytes(b"\x1b[13u"),
            KeyEffect::Submit,
            "kitty enter"
        );
        assert_eq!(
            classify_bytes(b"\x1b[13;2u"),
            KeyEffect::Edit,
            "kitty shift+enter"
        );
        assert_eq!(
            classify_bytes(b"\x1b[127u"),
            KeyEffect::Edit,
            "kitty backspace"
        );
        assert_eq!(
            classify_bytes(b"\x1b[97;1:3u"),
            KeyEffect::None,
            "kitty release"
        );
        assert_eq!(classify_bytes(b"\x7f"), KeyEffect::Edit, "DEL edits");
        assert_eq!(classify_bytes(b"\x03"), KeyEffect::None, "ctrl+c");
    }

    #[test]
    fn history_and_altgr_keys_start_a_draft() {
        let d = DraftState::default();
        let t = Duration::ZERO;
        d.note_key(&key(KeyCode::Up, KeyModifiers::NONE));
        assert!(d.is_drafting(t));
        d.note_key(&key(KeyCode::Enter, KeyModifiers::NONE));
        d.note_key(&key(
            KeyCode::Char('@'),
            KeyModifiers::CONTROL | KeyModifiers::ALT,
        ));
        assert!(d.is_drafting(t), "altgr text");
    }

    #[test]
    fn work_ends_a_draft_only_right_after_a_submit() {
        let d = DraftState::default();
        d.note(KeyEffect::Edit);
        assert!(
            !d.clear_after_submit(),
            "no submit yet: the agent started on its own"
        );
        assert!(d.is_drafting(Duration::ZERO));
        d.note_api_submit();
        assert!(d.clear_after_submit());
        assert!(!d.is_drafting(Duration::ZERO));
    }

    #[test]
    fn typing_right_after_a_submit_is_kept_when_work_starts() {
        let d = DraftState::default();
        d.note(KeyEffect::Submit);
        std::thread::sleep(Duration::from_millis(3));
        d.note(KeyEffect::Edit);
        assert!(
            !d.clear_after_submit(),
            "the next message was started after the submit"
        );
        assert!(d.is_drafting(Duration::ZERO));
    }

    #[test]
    fn kitty_modifier_only_keys_do_not_start_a_draft() {
        assert_eq!(classify_bytes(b"\x1b[57442u"), KeyEffect::None, "left ctrl");
        assert_eq!(
            classify_bytes(b"\x1b[57441;2u"),
            KeyEffect::None,
            "left shift"
        );
    }

    #[test]
    fn a_draft_expires_only_with_a_positive_timeout() {
        let d = DraftState::default();
        d.note(KeyEffect::Edit);
        assert!(d.is_drafting(Duration::from_secs(60)));
        d.backdate_for_test(61_000);
        assert!(!d.is_drafting(Duration::from_secs(60)));
        assert!(d.is_drafting(Duration::ZERO), "zero: never expires");
        assert!(d.idle_ms().unwrap() >= 61_000);
        d.clear();
        assert_eq!(d.idle_ms(), None);
    }
}
