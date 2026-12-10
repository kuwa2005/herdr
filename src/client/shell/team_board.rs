use super::*;
use crate::i18n::{t, Msg};
use serde::Deserialize;
use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime};

const REFRESH_INTERVAL: Duration = Duration::from_secs(1);
const REPLY_MAX_BYTES: usize = 16 * 1024;
const REPLY_MAX_LINES: usize = 200;
/// Registry entries are a few hundred bytes; refuse anything far larger.
const REGISTRY_MAX_BYTES: u64 = 64 * 1024;

/// Size and mtime of `tasks.json` when it was last read; equal keys skip a reload.
type RecordStamp = Option<(u64, SystemTime)>;

fn record_stamp(path: &Path) -> RecordStamp {
    let metadata = path.metadata().ok()?;
    Some((metadata.len(), metadata.modified().ok()?))
}

/// Board projection of `tasks.json`.
///
/// Only the keys the board shows are declared. serde's derived visitor skips
/// every other key (for example a task's `result` or `instructions`) with
/// `IgnoredAny`, which scans past the value without allocating it.
#[derive(Debug, Default, Deserialize)]
pub(super) struct TeamBoardModel {
    pub(super) goal: String,
    pub(super) outcome: String,
    pub(super) steps: Option<u32>,
    #[serde(skip)]
    pub(super) step: u32,
    #[serde(skip)]
    pub(super) summary: String,
    #[serde(default, rename = "tasks")]
    pub(super) rows: Vec<TeamBoardRow>,
    #[serde(default)]
    members: Vec<TeamBoardMember>,
    #[serde(default)]
    plans: Vec<TeamBoardPlan>,
    current_plan: Option<TeamBoardPlan>,
}

#[derive(Debug, Deserialize)]
struct TeamBoardMember {
    role: String,
    #[serde(default)]
    title: String,
}

#[derive(Debug, Deserialize)]
struct TeamBoardPlan {
    step: u32,
    #[serde(default)]
    summary: String,
}

#[derive(Debug, Deserialize)]
pub(super) struct TeamBoardRow {
    pub(super) step: u32,
    pub(super) id: String,
    role: String,
    #[serde(skip)]
    pub(super) title: String,
    pub(super) kind: Option<String>,
    pub(super) state: String,
    #[serde(default = "first_attempt")]
    pub(super) attempt: u32,
    pub(super) verdict: Option<String>,
    #[serde(default)]
    pub(super) reply_path: PathBuf,
}

fn first_attempt() -> u32 {
    1
}

impl TeamBoardModel {
    fn load(path: &Path) -> io::Result<Self> {
        // One read plus `from_slice` is much faster than `from_reader`, which
        // pulls the (potentially multi-megabyte) record byte by byte.
        let mut model: Self = serde_json::from_slice(&fs::read(path)?)?;
        let titles: HashMap<_, _> = model
            .members
            .drain(..)
            .filter(|member| !member.title.trim().is_empty())
            .map(|member| (member.role, member.title))
            .collect();
        for row in &mut model.rows {
            row.title = titles.get(&row.role).unwrap_or(&row.role).clone();
        }
        model.step = model
            .rows
            .iter()
            .map(|row| row.step)
            .chain(model.plans.iter().map(|plan| plan.step))
            .chain(model.current_plan.iter().map(|plan| plan.step))
            .max()
            .unwrap_or(0);
        if let Some(plan) = model.current_plan.take().or_else(|| model.plans.pop()) {
            model.summary = plan
                .summary
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ");
        }
        model.plans.clear();
        Ok(model)
    }
}

#[derive(Debug, Deserialize)]
struct TeamRegistry {
    run_dir: PathBuf,
    panes: Vec<String>,
}

fn running_team_dir(registry_root: &Path, pane_id: &str) -> Option<PathBuf> {
    // Match herdr-turns' per-user registry name and pane-ID escaping.
    let name: String = pane_id
        .chars()
        .map(|ch| {
            if ch.is_ascii_alphanumeric() || matches!(ch, '_' | '.' | '-') {
                ch
            } else {
                '_'
            }
        })
        .collect();
    let directory = format!("herdr-turns-teams-{}", crate::platform::local_user_id());
    let directory = registry_root.join(directory);
    let directory_metadata = fs::symlink_metadata(&directory).ok()?;
    if !directory_metadata.is_dir() || !crate::platform::owned_by_local_user(&directory_metadata) {
        return None;
    }
    // The directory is ours and sits in sticky /tmp, so others cannot swap it.
    // The entry is checked on the opened descriptor (no symlink, regular file,
    // owned by us), which closes the check-then-open window.
    let path = directory.join(format!("{name}.json"));
    let mut bytes = Vec::new();
    crate::platform::open_owned_regular_file(&path)
        .ok()?
        .take(REGISTRY_MAX_BYTES + 1)
        .read_to_end(&mut bytes)
        .ok()?;
    if bytes.len() as u64 > REGISTRY_MAX_BYTES {
        return None;
    }
    let record: TeamRegistry = serde_json::from_slice(&bytes).ok()?;
    (record.run_dir.is_absolute() && record.panes.iter().any(|pane| pane == pane_id))
        .then_some(record.run_dir)
}

#[derive(Debug)]
pub(super) struct TeamBoardDetail {
    pub(super) path: PathBuf,
    pub(super) lines: Vec<String>,
    pub(super) truncated: bool,
    pub(super) scroll: usize,
}

impl TeamBoardDetail {
    fn load(run_dir: &Path, path: &Path) -> io::Result<Self> {
        let root = run_dir.canonicalize()?;
        let requested = root.join(path);
        let path = requested.canonicalize()?;
        if !path.starts_with(&root) || path.file_name().is_none_or(|name| name != "reply.md") {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        // Open the requested path, not the canonical one, so that a symlinked
        // reply.md is refused (O_NOFOLLOW on Unix). The helper also checks on
        // the opened handle that it is a regular file owned by this user.
        let mut bytes = Vec::new();
        crate::platform::open_owned_regular_file(&requested)?
            .take((REPLY_MAX_BYTES + 1) as u64)
            .read_to_end(&mut bytes)?;
        let byte_limit = bytes.len() > REPLY_MAX_BYTES;
        bytes.truncate(REPLY_MAX_BYTES);
        let text = String::from_utf8_lossy(&bytes);
        let mut lines = text.lines();
        let visible = lines
            .by_ref()
            .take(REPLY_MAX_LINES)
            .map(|line| {
                line.chars()
                    .map(|ch| if ch.is_control() { ' ' } else { ch })
                    .collect()
            })
            .collect();
        Ok(Self {
            path,
            lines: visible,
            truncated: byte_limit || lines.next().is_some(),
            scroll: 0,
        })
    }
}

#[derive(Debug)]
pub(super) struct ClientTeamBoardOverlay {
    pub(super) run_dir: PathBuf,
    pub(super) model: Option<TeamBoardModel>,
    pub(super) selected: usize,
    pub(super) detail: Option<TeamBoardDetail>,
    pub(super) error: Option<String>,
    checked_at: Instant,
    record_stamp: RecordStamp,
    scroll: usize,
    last_click: Option<(usize, Instant)>,
}

impl ClientTeamBoardOverlay {
    fn open(run_dir: PathBuf, language: crate::config::UiLanguage, now: Instant) -> Self {
        let mut board = Self {
            run_dir,
            model: None,
            selected: 0,
            detail: None,
            error: None,
            checked_at: now,
            record_stamp: None,
            scroll: 0,
            last_click: None,
        };
        board.reload_board(language);
        board
    }

    fn record_path(&self) -> PathBuf {
        self.run_dir.join("tasks.json")
    }

    fn reload_board(&mut self, language: crate::config::UiLanguage) {
        let path = self.record_path();
        self.record_stamp = record_stamp(&path);
        self.load_board(&path, language);
    }

    fn load_board(&mut self, path: &Path, language: crate::config::UiLanguage) {
        match TeamBoardModel::load(path) {
            Ok(model) => {
                let previously_selected = self.selected_row().map(|row| &row.id);
                self.selected = previously_selected
                    .and_then(|id| model.rows.iter().position(|row| &row.id == id))
                    .unwrap_or_else(|| self.selected.min(model.rows.len().saturating_sub(1)));
                self.model = Some(model);
                self.error = None;
            }
            Err(error) => {
                self.error = Some(format!(
                    "{} ({error})",
                    t(language, Msg::TeamBoardReadFailed)
                ))
            }
        }
        self.last_click = None;
    }

    pub(super) fn selected_row(&self) -> Option<&TeamBoardRow> {
        self.model.as_ref()?.rows.get(self.selected)
    }

    pub(super) fn visible_start(&self, page: usize) -> usize {
        let count = self.model.as_ref().map_or(0, |model| model.rows.len());
        self.scroll
            .min(self.selected)
            .max(self.selected.saturating_add(1).saturating_sub(page.max(1)))
            .min(count.saturating_sub(page))
    }

    fn move_selection(&mut self, delta: isize, page: usize) {
        self.last_click = None;
        if let Some(detail) = self.detail.as_mut() {
            detail.scroll = detail
                .scroll
                .saturating_add_signed(delta)
                .min(detail.lines.len().saturating_sub(page));
        } else if let Some(model) = self.model.as_ref() {
            self.scroll = self.visible_start(page);
            self.selected = self
                .selected
                .saturating_add_signed(delta)
                .min(model.rows.len().saturating_sub(1));
            self.scroll = self.visible_start(page);
        }
    }

    fn scroll_view(&mut self, delta: isize, page: usize) {
        self.last_click = None;
        if self.detail.is_some() {
            self.move_selection(delta, page);
        } else if let Some(model) = self.model.as_ref() {
            self.scroll = self
                .visible_start(page)
                .saturating_add_signed(delta)
                .min(model.rows.len().saturating_sub(page));
            self.selected = self.selected.clamp(self.scroll, self.scroll + page - 1);
        }
    }

    fn open_reply(&mut self, language: crate::config::UiLanguage) {
        self.last_click = None;
        let Some(row) = self
            .selected_row()
            .filter(|row| !row.reply_path.as_os_str().is_empty())
        else {
            self.error = Some(t(language, Msg::TeamBoardNoReply).into());
            return;
        };
        self.load_reply(&row.reply_path.clone(), language);
    }

    fn load_reply(&mut self, path: &Path, language: crate::config::UiLanguage) {
        match TeamBoardDetail::load(&self.run_dir, path) {
            Ok(detail) => {
                self.detail = Some(detail);
                self.error = None;
            }
            Err(error) => {
                self.error = Some(format!(
                    "{} ({error})",
                    t(language, Msg::TeamBoardReplyFailed)
                ))
            }
        }
    }

    fn click_row(
        &mut self,
        row_on_screen: usize,
        page: usize,
        language: crate::config::UiLanguage,
        now: Instant,
    ) {
        let start = self.visible_start(page);
        let index = start + row_on_screen;
        if self
            .model
            .as_ref()
            .is_none_or(|model| index >= model.rows.len())
        {
            return;
        }
        self.scroll = start;
        self.selected = index;
        if self.last_click.is_some_and(|(previous, at)| {
            previous == index && now.duration_since(at) <= Duration::from_millis(350)
        }) {
            self.last_click = None;
            self.open_reply(language);
        } else {
            self.last_click = Some((index, now));
        }
    }

    fn tick(&mut self, now: Instant, language: crate::config::UiLanguage) -> bool {
        if now.duration_since(self.checked_at) < REFRESH_INTERVAL {
            return false;
        }
        self.checked_at = now;
        let path = self.record_path();
        let stamp = record_stamp(&path);
        if self.record_stamp == stamp {
            return false;
        }
        self.record_stamp = stamp;
        self.load_board(&path, language);
        true
    }
}

impl ClientShellState {
    pub(super) fn open_team_board(
        &mut self,
        pane_id: &str,
        in_team: bool,
        saved: Option<ClientTeamResume>,
    ) {
        if !self.active_endpoint_id.is_local() {
            return;
        }
        let run_dir = if in_team {
            running_team_dir(&std::env::temp_dir(), pane_id)
                .or_else(|| start_turns::find_team_resume(self, pane_id).map(|run| run.run_dir))
        } else {
            saved.map(|run| run.run_dir)
        };
        if let Some(run_dir) = run_dir {
            self.overlay = Some(ClientShellOverlay::TeamBoard(ClientTeamBoardOverlay::open(
                run_dir,
                self.config.language,
                Instant::now(),
            )));
        } else {
            self.set_endpoint_error(t(self.config.language, Msg::TeamBoardRunMissing));
        }
    }

    pub(crate) fn tick_team_board(&mut self, now: Instant) -> bool {
        if let Some(ClientShellOverlay::TeamBoard(board)) = self.overlay.as_mut() {
            return board.tick(now, self.config.language);
        }
        false
    }

    pub(super) fn route_team_board_key(
        &mut self,
        key: &crate::input::TerminalKey,
        outcome: &mut ClientShellInput,
    ) -> bool {
        let Some(ClientShellOverlay::TeamBoard(board)) = self.overlay.as_mut() else {
            return false;
        };
        if key.kind == crossterm::event::KeyEventKind::Release {
            return true;
        }
        let language = self.config.language;
        let page = usize::from(self.hits.team_board_body.height).max(1);
        match key.code {
            KeyCode::Esc if board.detail.is_some() => {
                board.detail = None;
                board.error = None;
            }
            KeyCode::Esc => self.overlay = None,
            KeyCode::Up => board.move_selection(-1, page),
            KeyCode::Down => board.move_selection(1, page),
            KeyCode::PageUp => board.move_selection(-(page as isize), page),
            KeyCode::PageDown => board.move_selection(page as isize, page),
            KeyCode::Enter if board.detail.is_none() => board.open_reply(language),
            KeyCode::Char('r') => {
                board.checked_at = Instant::now();
                board.reload_board(language);
                let path = board
                    .detail
                    .as_ref()
                    .filter(|_| board.error.is_none())
                    .map(|detail| detail.path.clone());
                if let Some(path) = path {
                    board.load_reply(&path, language);
                }
            }
            _ => return true,
        }
        outcome.repaint = true;
        true
    }

    pub(super) fn route_team_board_mouse(
        &mut self,
        mouse: crossterm::event::MouseEvent,
        outcome: &mut ClientShellInput,
    ) -> bool {
        use crossterm::event::{MouseButton, MouseEventKind};
        let Some(ClientShellOverlay::TeamBoard(board)) = self.overlay.as_mut() else {
            return false;
        };
        let body = self.hits.team_board_body;
        let page = usize::from(body.height).max(1);
        match mouse.kind {
            MouseEventKind::ScrollUp => board.scroll_view(-3, page),
            MouseEventKind::ScrollDown => board.scroll_view(3, page),
            MouseEventKind::Down(MouseButton::Left)
                if board.detail.is_none() && contains(body, (mouse.column, mouse.row)) =>
            {
                board.click_row(
                    usize::from(mouse.row - body.y),
                    page,
                    self.config.language,
                    Instant::now(),
                );
            }
            _ => return true,
        }
        outcome.repaint = true;
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::UiLanguage::En;
    use crate::input::TerminalKey;
    use crossterm::event::{KeyModifiers, MouseButton, MouseEvent, MouseEventKind};
    use serde_json::json;
    use std::fs::File;

    struct Fixture(PathBuf);

    impl Fixture {
        fn new(name: &str) -> Self {
            let directory = std::env::temp_dir()
                .join(format!("herdr-team-board-{name}-{}", std::process::id()));
            fs::create_dir(&directory).unwrap();
            Self(directory)
        }

        fn record(&self, value: serde_json::Value) -> PathBuf {
            let path = self.0.join("tasks.json");
            fs::write(&path, value.to_string()).unwrap();
            path
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn team_board_projects_board_fields_and_older_records() {
        let fixture = Fixture::new("projection");
        let mut record = json!({
            "goal": "Build it", "outcome": "running", "steps": 10,
            "current_plan": {"step": 3, "status": "CONTINUE", "summary": "Apply\n changes"},
            "plans": [{"step": 1, "summary": "Earlier"}],
            "members": [{"role":"impl", "title":"Implementation"}],
            "tasks": [
                {"step":2, "id":"edit", "role":"impl", "state":"done", "attempt":2,
                 "kind":"implement", "reply_path":"cases/main/reply.md", "result":{"ignored":true},
                 "instructions":["ignored"]},
                {"step":2, "id":"check", "role":"review", "state":"failed", "verdict":"REVISE"},
            ],
        });
        let model = TeamBoardModel::load(&fixture.record(record.clone())).unwrap();
        assert_eq!(
            (model.step, model.steps, model.summary.as_str()),
            (3, Some(10), "Apply changes")
        );
        assert_eq!(model.rows[0].title, "Implementation");
        assert_eq!(model.rows[0].kind.as_deref(), Some("implement"));
        assert_eq!(model.rows[0].attempt, 2);
        assert_eq!(model.rows[1].title, "review");
        assert_eq!(model.rows[1].attempt, 1);
        assert_eq!(model.rows[1].verdict.as_deref(), Some("REVISE"));
        let legacy = record.as_object_mut().unwrap();
        legacy.remove("steps");
        legacy.remove("current_plan");
        let model = TeamBoardModel::load(&fixture.record(record)).unwrap();
        assert_eq!(
            (model.step, model.steps, model.summary.as_str()),
            (2, None, "Earlier")
        );
    }

    #[test]
    fn team_board_local_registry_matches_the_requested_pane() {
        let fixture = Fixture::new("registry");
        let registry = fixture.0.join(format!(
            "herdr-turns-teams-{}",
            crate::platform::local_user_id()
        ));
        fs::create_dir(&registry).unwrap();
        let entry = registry.join("w1_p2.json");
        fs::write(
            &entry,
            json!({"run_dir": fixture.0, "panes": ["w1:p2"]}).to_string(),
        )
        .unwrap();
        assert_eq!(
            running_team_dir(&fixture.0, "w1:p2"),
            Some(fixture.0.clone())
        );
        assert!(running_team_dir(&fixture.0, "w1/p2").is_none());
    }

    #[cfg(unix)]
    #[test]
    fn team_board_registry_rejects_symlinked_and_oversized_entries() {
        let fixture = Fixture::new("registry-symlink");
        let registry = fixture.0.join(format!(
            "herdr-turns-teams-{}",
            crate::platform::local_user_id()
        ));
        fs::create_dir(&registry).unwrap();
        let target = fixture.0.join("planted.json");
        fs::write(
            &target,
            json!({"run_dir": fixture.0, "panes": ["w1:p2"]}).to_string(),
        )
        .unwrap();
        std::os::unix::fs::symlink(&target, registry.join("w1_p2.json")).unwrap();
        assert!(running_team_dir(&fixture.0, "w1:p2").is_none());

        let padding = "x".repeat(REGISTRY_MAX_BYTES as usize);
        fs::write(
            registry.join("w1_p3.json"),
            json!({"run_dir": fixture.0, "panes": ["w1:p3"], "pad": padding}).to_string(),
        )
        .unwrap();
        assert!(running_team_dir(&fixture.0, "w1:p3").is_none());
    }

    #[test]
    fn team_board_reads_rows_from_a_record_with_huge_results() {
        let fixture = Fixture::new("huge");
        let huge = "r".repeat(8 * 1024 * 1024);
        let path = fixture.record(json!({
            "goal": "Build it", "outcome": "running", "steps": 4,
            "members": [{"role": "impl", "title": "Implementation", "extra": huge}],
            "tasks": [
                {"step": 1, "id": "big", "role": "impl", "state": "done",
                 "result": {"text": huge, "nested": [huge, {"deep": huge}]},
                 "instructions": huge, "reply_path": "cases/a/reply.md"},
                {"step": 2, "id": "next", "role": "impl", "state": "running"},
            ],
        }));
        let model = TeamBoardModel::load(&path).unwrap();
        assert_eq!(model.goal, "Build it");
        assert_eq!(model.step, 2);
        let rows: Vec<_> = model
            .rows
            .iter()
            .map(|row| (row.id.as_str(), row.state.as_str(), row.title.as_str()))
            .collect();
        assert_eq!(
            rows,
            [
                ("big", "done", "Implementation"),
                ("next", "running", "Implementation")
            ]
        );
        assert_eq!(model.rows[0].reply_path, Path::new("cases/a/reply.md"));
    }

    #[test]
    fn team_board_reloads_when_size_changes_even_with_the_same_mtime() {
        let fixture = Fixture::new("stamp");
        let path = fixture.record(json!({"goal":"Short", "outcome":"running"}));
        let now = Instant::now();
        let mut board = ClientTeamBoardOverlay::open(fixture.0.clone(), En, now);
        let (_, mtime) = board.record_stamp.unwrap();
        fixture.record(json!({"goal":"A longer goal", "outcome":"running"}));
        File::options()
            .write(true)
            .open(&path)
            .unwrap()
            .set_times(fs::FileTimes::new().set_modified(mtime))
            .unwrap();
        assert!(board.tick(now + REFRESH_INTERVAL, En));
        assert_eq!(board.model.as_ref().unwrap().goal, "A longer goal");
    }

    #[test]
    fn team_board_selection_pages_scrolls_and_opens_replies() {
        let fixture = Fixture::new("navigation");
        let rows: Vec<_> = (1..=8)
            .map(|index| {
                json!({
                    "step":index, "id":format!("task-{index}"), "role":"impl", "state":"done",
                    "reply_path":"reply.md"
                })
            })
            .collect();
        fixture.record(json!({"goal":"Build it", "outcome":"running", "tasks":rows}));
        fs::write(fixture.0.join("reply.md"), "reply line\n".repeat(12)).unwrap();
        let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
        state.overlay = Some(ClientShellOverlay::TeamBoard(ClientTeamBoardOverlay::open(
            fixture.0.clone(),
            En,
            Instant::now(),
        )));
        state.hits.team_board_body = Rect::new(5, 8, 50, 3);
        let mut outcome = ClientShellInput::default();
        state.route_overlay_key(
            &TerminalKey::new(KeyCode::PageDown, KeyModifiers::NONE),
            &mut outcome,
        );
        let get_board = |state: &ClientShellState| match state.overlay.as_ref() {
            Some(ClientShellOverlay::TeamBoard(board)) => (
                board.selected,
                board.visible_start(3),
                board.detail.as_ref().map(|d| d.scroll),
            ),
            _ => panic!("expected board"),
        };
        assert_eq!(get_board(&state), (3, 1, None));
        let mouse = |kind, row| MouseEvent {
            kind,
            column: 6,
            row,
            modifiers: KeyModifiers::NONE,
        };
        state.handle_mouse(mouse(MouseEventKind::ScrollDown, 8), &mut outcome);
        assert_eq!(get_board(&state), (4, 4, None));
        let click = mouse(MouseEventKind::Down(MouseButton::Left), 9);
        state.handle_mouse(click, &mut outcome);
        assert_eq!(get_board(&state), (5, 4, None));
        state.handle_mouse(click, &mut outcome);
        assert_eq!(get_board(&state), (5, 4, Some(0)));
        state.route_overlay_key(
            &TerminalKey::new(KeyCode::Down, KeyModifiers::NONE),
            &mut outcome,
        );
        assert_eq!(get_board(&state), (5, 4, Some(1)));
        state.route_overlay_key(
            &TerminalKey::new(KeyCode::Esc, KeyModifiers::NONE),
            &mut outcome,
        );
        assert_eq!(get_board(&state), (5, 4, None));
        state.route_overlay_key(
            &TerminalKey::new(KeyCode::Enter, KeyModifiers::NONE),
            &mut outcome,
        );
        assert_eq!(get_board(&state), (5, 4, Some(0)));
        state.route_overlay_key(
            &TerminalKey::new(KeyCode::Esc, KeyModifiers::NONE),
            &mut outcome,
        );
        state.route_overlay_key(
            &TerminalKey::new(KeyCode::Esc, KeyModifiers::NONE),
            &mut outcome,
        );
        assert!(state.overlay.is_none());
    }

    #[test]
    fn team_board_reply_preview_is_bounded_and_stays_in_its_run_directory() {
        let fixture = Fixture::new("reply");
        let other = Fixture::new("reply-outside");
        fs::write(other.0.join("reply.md"), "outside").unwrap();
        assert!(TeamBoardDetail::load(&fixture.0, &other.0.join("reply.md")).is_err());
        let reply = fixture.0.join("reply.md");
        fs::write(&reply, "x".repeat(REPLY_MAX_BYTES + 1)).unwrap();
        let detail = TeamBoardDetail::load(&fixture.0, &reply).unwrap();
        assert!(detail.truncated);
        assert_eq!(detail.lines[0].len(), REPLY_MAX_BYTES);
        fs::write(&reply, "row\n".repeat(REPLY_MAX_LINES + 1)).unwrap();
        let detail = TeamBoardDetail::load(&fixture.0, Path::new("reply.md")).unwrap();
        assert!(detail.truncated);
        assert_eq!(detail.lines.len(), REPLY_MAX_LINES);
    }

    #[cfg(unix)]
    #[test]
    fn team_board_reply_preview_refuses_a_symlinked_reply() {
        let fixture = Fixture::new("reply-symlink");
        let target = fixture.0.join("cases/a");
        fs::create_dir_all(&target).unwrap();
        fs::write(target.join("reply.md"), "real reply").unwrap();
        let linked = fixture.0.join("cases/b");
        fs::create_dir_all(&linked).unwrap();
        std::os::unix::fs::symlink(target.join("reply.md"), linked.join("reply.md")).unwrap();
        assert!(TeamBoardDetail::load(&fixture.0, Path::new("cases/b/reply.md")).is_err());
        let detail = TeamBoardDetail::load(&fixture.0, Path::new("cases/a/reply.md")).unwrap();
        assert_eq!(detail.lines, ["real reply"]);
    }

    #[test]
    fn team_board_polls_mtime_at_most_once_per_second() {
        let fixture = Fixture::new("mtime");
        let path = fixture.record(json!({"goal":"First", "outcome":"running"}));
        let now = Instant::now();
        let mut board = ClientTeamBoardOverlay::open(fixture.0.clone(), En, now);
        fixture.record(json!({"goal":"Second", "outcome":"done"}));
        let first_mtime = board.record_stamp.unwrap().1;
        File::options()
            .write(true)
            .open(path)
            .unwrap()
            .set_times(fs::FileTimes::new().set_modified(first_mtime + Duration::from_secs(2)))
            .unwrap();
        assert!(!board.tick(now + Duration::from_millis(999), En));
        assert_eq!(board.model.as_ref().unwrap().goal, "First");
        assert!(board.tick(now + REFRESH_INTERVAL, En));
        assert_eq!(board.model.as_ref().unwrap().goal, "Second");
        assert!(!board.tick(now + REFRESH_INTERVAL * 2, En));
        let path = fixture.record(json!({"goal":"Manual", "outcome":"done"}));
        File::options()
            .write(true)
            .open(path)
            .unwrap()
            .set_times(fs::FileTimes::new().set_modified(board.record_stamp.unwrap().1))
            .unwrap();
        assert!(!board.tick(now + REFRESH_INTERVAL * 3, En));
        let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
        state.overlay = Some(ClientShellOverlay::TeamBoard(board));
        state.route_overlay_key(
            &TerminalKey::new(KeyCode::Char('r'), KeyModifiers::NONE),
            &mut ClientShellInput::default(),
        );
        let Some(ClientShellOverlay::TeamBoard(board)) = state.overlay.as_ref() else {
            panic!("expected board");
        };
        assert_eq!(board.model.as_ref().unwrap().goal, "Manual");
    }
}
