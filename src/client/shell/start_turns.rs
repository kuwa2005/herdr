use super::*;
use crate::i18n::{t, Msg};
use std::fs;
use std::io::{self, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::time::{SystemTime, UNIX_EPOCH};

pub(super) const START_TURNS_DEFAULT: u32 = 5;
pub(super) const START_TURNS_MIN: u32 = 1;
pub(super) const START_TURNS_MAX: u32 = 10;
pub(super) const SPAWN_REPORTS_DEFAULT: u32 = 3;
pub(super) const SPAWN_REPORTS_MIN: u32 = 1;
pub(super) const DIALOG_ROUNDS_DEFAULT: u32 = 3;
pub(super) const DIALOG_ROUNDS_MIN: u32 = 1;
pub(super) const DIALOG_ROUNDS_MAX: u32 = 20;
/// Display-metadata token that ``herdr-turns turn-dialog`` sets on both
/// participants while a dialog runs.
pub(super) const DIALOG_METADATA_TOKEN: &str = "herdr_dialog";
/// Display-metadata token that ``herdr-turns turn-team`` sets on every
/// member while a team runs.
pub(super) const TEAM_METADATA_TOKEN: &str = "herdr_team";
pub(super) const TEAM_STEPS_DEFAULT: u32 = 10;
const TEAM_EXTRA_STEPS_DEFAULT: u32 = 3;
const TEAM_RESUME_SCAN_LIMIT: usize = 20;
// The runner accepts these tasks.json versions independently of plan.json.
const TEAM_RECORD_SCHEMA_VERSIONS: [u32; 2] = [1, 2];
pub(super) const TEAM_STEPS_MIN: u32 = 1;
pub(super) const TEAM_STEPS_MAX: u32 = 20;
/// Role presets for team members: ``(role key, writes files)``. ``auto``
/// (the default) lets the leader assign any kind of work; it may repeat, and
/// ``herdr-turns`` gives each auto member a unique key.
pub(super) const TEAM_ROLE_PRESETS: [(&str, bool); 5] = [
    ("auto", true),
    ("impl", true),
    ("review", false),
    ("test", false),
    ("research", false),
];
/// Role index meaning "type your own role key".
pub(super) const TEAM_ROLE_CUSTOM: usize = TEAM_ROLE_PRESETS.len();
/// Role key that may be given to several members.
const TEAM_ROLE_AUTO: &str = "auto";
const TEAM_ROLE_KEY_MAX: usize = 32;

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct StartTurnsLaunch {
    pub(super) program: String,
    pub(super) args: Vec<String>,
    pub(super) env: Vec<(String, String)>,
    pub(super) workdir: PathBuf,
}

pub(super) fn validate_start_turns_form(goal: &str, turns: &str) -> Result<(String, u32), String> {
    let goal = goal.trim();
    if goal.is_empty() {
        return Err("goal is required".into());
    }
    let turns = turns.trim();
    if turns.is_empty() {
        return Err(format!("turns must be {START_TURNS_MIN}-{START_TURNS_MAX}"));
    }
    let parsed: u32 = turns
        .parse()
        .map_err(|_| format!("turns must be {START_TURNS_MIN}-{START_TURNS_MAX}"))?;
    if !(START_TURNS_MIN..=START_TURNS_MAX).contains(&parsed) {
        return Err(format!("turns must be {START_TURNS_MIN}-{START_TURNS_MAX}"));
    }
    Ok((goal.to_owned(), parsed))
}

pub(super) fn validate_spawn_reports(reports: &str) -> Result<u32, String> {
    let message = || format!("reports must be at least {SPAWN_REPORTS_MIN}");
    let parsed: u32 = reports.trim().parse().map_err(|_| message())?;
    if parsed < SPAWN_REPORTS_MIN {
        return Err(message());
    }
    Ok(parsed)
}

/// Validate the pane-dialog form (on-screen order: topic, rounds, target).
pub(super) fn validate_dialog_form(
    topic: &str,
    rounds: &str,
    target: &str,
    own_label: Option<&str>,
) -> Result<(String, u32, String), String> {
    let topic = topic.trim();
    if topic.is_empty() {
        return Err("topic is required".into());
    }
    let message = || format!("rounds must be {DIALOG_ROUNDS_MIN}-{DIALOG_ROUNDS_MAX}");
    let rounds: u32 = rounds.trim().parse().map_err(|_| message())?;
    if !(DIALOG_ROUNDS_MIN..=DIALOG_ROUNDS_MAX).contains(&rounds) {
        return Err(message());
    }
    let target = target.trim();
    if target.is_empty() {
        return Err("target pane name is required".into());
    }
    if own_label == Some(target) {
        return Err("target must be another pane".into());
    }
    Ok((topic.to_owned(), rounds, target.to_owned()))
}

/// Build ``herdr-turns turn-dialog --to NAME --rounds N --topic=...``.
pub(super) fn build_pane_dialog_launch(
    pane_id: &str,
    workdir: &Path,
    topic: &str,
    rounds: u32,
    target: &str,
    program: &str,
) -> StartTurnsLaunch {
    StartTurnsLaunch {
        program: program.to_owned(),
        args: vec![
            "turn-dialog".into(),
            format!("--to={target}"),
            "--rounds".into(),
            rounds.to_string(),
            format!("--topic={topic}"),
            "--notes-dir".into(),
            workdir.join("dialog-notes").display().to_string(),
            "--daemon".into(),
        ],
        env: vec![
            ("HERDR_ENV".into(), "1".into()),
            ("HERDR_PANE_ID".into(), pane_id.to_owned()),
        ],
        workdir: workdir.to_path_buf(),
    }
}

/// Build ``herdr-turns turn-dialog-stop`` for the pane's running dialog.
pub(super) fn build_dialog_stop_launch(
    pane_id: &str,
    workdir: &Path,
    program: &str,
) -> StartTurnsLaunch {
    StartTurnsLaunch {
        program: program.to_owned(),
        args: vec!["turn-dialog-stop".into()],
        env: vec![
            ("HERDR_ENV".into(), "1".into()),
            ("HERDR_PANE_ID".into(), pane_id.to_owned()),
        ],
        workdir: workdir.to_path_buf(),
    }
}

/// Build ``herdr-turns turn-team stop`` for the pane's running team.
pub(super) fn build_team_stop_launch(
    pane_id: &str,
    workdir: &Path,
    program: &str,
) -> StartTurnsLaunch {
    StartTurnsLaunch {
        program: program.to_owned(),
        args: vec!["turn-team".into(), "stop".into()],
        env: vec![
            ("HERDR_ENV".into(), "1".into()),
            ("HERDR_PANE_ID".into(), pane_id.to_owned()),
        ],
        workdir: workdir.to_path_buf(),
    }
}

#[derive(serde::Deserialize)]
struct SavedTeamRun {
    schema_version: u32,
    case: String,
    outcome: String,
    members: Vec<SavedTeamMember>,
    plans: Vec<SavedTeamStep>,
    tasks: Vec<SavedTeamStep>,
}

#[derive(serde::Deserialize)]
struct SavedTeamMember {
    role: String,
    pane: String,
}

#[derive(serde::Deserialize)]
struct SavedTeamStep {
    step: u32,
}

impl SavedTeamRun {
    fn read(run_dir: &Path, pane_id: &str) -> Option<Self> {
        let file = fs::File::open(run_dir.join("tasks.json")).ok()?;
        let record: Self = serde_json::from_reader(BufReader::new(file)).ok()?;
        (record.case == "main"
            && record
                .members
                .iter()
                .any(|member| member.role == "leader" && member.pane == pane_id))
        .then_some(record)
    }

    fn resumable(self, run_dir: PathBuf) -> Option<ClientTeamResume> {
        if !TEAM_RECORD_SCHEMA_VERSIONS.contains(&self.schema_version)
            || !matches!(
                self.outcome.as_str(),
                "step-limit"
                    | "asking"
                    | "stopped"
                    | "stopped-by-leader"
                    | "failed"
                    | "plan-invalid"
            )
        {
            return None;
        }
        let step_dirs = fs::read_dir(run_dir.join("cases/main/steps"))
            .into_iter()
            .flatten()
            .flatten()
            .filter_map(|entry| entry.file_name().to_str()?.parse::<u32>().ok());
        let completed_steps = self
            .plans
            .into_iter()
            .chain(self.tasks)
            .map(|entry| entry.step)
            .chain(step_dirs)
            .max()
            .unwrap_or(0);
        (completed_steps < TEAM_STEPS_MAX).then_some(ClientTeamResume {
            run_dir,
            completed_steps,
            outcome: self.outcome,
        })
    }
}

fn is_timestamped_team_run(name: &str) -> bool {
    let (date, time) = match name.split_once('-') {
        Some(parts) => parts,
        None => return false,
    };
    date.len() == 8
        && time.len() == 6
        && date
            .bytes()
            .chain(time.bytes())
            .all(|byte| byte.is_ascii_digit())
}

pub(super) fn find_team_resume(
    state: &ClientShellState,
    pane_id: &str,
) -> Option<ClientTeamResume> {
    let snapshot = state.snapshot.as_deref()?;
    let pane = snapshot.panes.iter().find(|pane| pane.pane_id == pane_id)?;
    let workspace = snapshot
        .workspaces
        .iter()
        .find(|workspace| workspace.workspace_id == pane.workspace_id);
    let mut roots = Vec::new();
    for cwd in pane
        .foreground_cwd
        .iter()
        .chain(&pane.cwd)
        .chain(workspace.map(|workspace| &workspace.new_workspace_cwd))
    {
        let cwd = Path::new(cwd);
        if cwd.is_absolute() && !roots.contains(&cwd) {
            roots.push(cwd);
        }
    }

    // The runner clears herdr_team when it exits. Its durable tasks.json
    // associates the leader's pane ID with the timestamped run directory;
    // labels may change. Check only when opening a local pane menu, and let
    // the latest matching run decide whether that pane can resume.
    let mut runs = Vec::with_capacity(TEAM_RESUME_SCAN_LIMIT);
    for root in roots {
        let Ok(entries) = fs::read_dir(root.join("team-notes")) else {
            continue;
        };
        for entry in entries.flatten() {
            let name = entry.file_name();
            if !name.to_str().is_some_and(is_timestamped_team_run) {
                continue;
            }
            let index = runs.partition_point(|(previous, _)| previous >= &name);
            if index < TEAM_RESUME_SCAN_LIMIT && entry.file_type().is_ok_and(|kind| kind.is_dir()) {
                if runs.len() == TEAM_RESUME_SCAN_LIMIT {
                    runs.pop();
                }
                runs.insert(index, (name, entry.path()));
            }
        }
    }
    let (path, record) = runs.into_iter().find_map(|(_, path)| {
        let record = SavedTeamRun::read(&path, pane_id)?;
        Some((path, record))
    })?;
    record.resumable(path)
}

fn validate_team_resume_steps(input: &str, completed_steps: u32) -> Option<u32> {
    let available = TEAM_STEPS_MAX.saturating_sub(completed_steps);
    let steps = input.trim().parse().ok()?;
    (TEAM_STEPS_MIN..=available)
        .contains(&steps)
        .then_some(steps)
}

fn build_team_resume_launch(
    pane_id: &str,
    workdir: &Path,
    run_dir: &Path,
    steps: u32,
    reply_path: Option<&Path>,
) -> StartTurnsLaunch {
    let mut args = vec![
        "turn-team".into(),
        "resume".into(),
        "--run-dir".into(),
        run_dir.display().to_string(),
        "--extra-steps".into(),
        steps.to_string(),
    ];
    if let Some(path) = reply_path {
        args.push("--owner-reply-file".into());
        args.push(path.display().to_string());
    }
    args.push("--daemon".into());
    StartTurnsLaunch {
        program: "herdr-turns".into(),
        args,
        env: vec![
            ("HERDR_ENV".into(), "1".into()),
            ("HERDR_PANE_ID".into(), pane_id.into()),
        ],
        workdir: workdir.to_path_buf(),
    }
}

/// Pane names of agent panes the leader can add to its team: same tab
/// first, then the rest, without the leader and without unnamed panes.
pub(super) fn team_candidates(
    snapshot: &crate::protocol::ClientShellSnapshot,
    leader_pane_id: &str,
) -> Vec<String> {
    let leader_tab = snapshot
        .panes
        .iter()
        .find(|pane| pane.pane_id == leader_pane_id)
        .map(|pane| pane.tab_id.as_str());
    let is_agent = |id: &str| {
        snapshot.agents.iter().any(|agent| {
            agent.pane_id == id
                && agent
                    .agent
                    .as_deref()
                    .is_some_and(|kind| !kind.trim().is_empty())
        })
    };
    let mut panes: Vec<_> = snapshot
        .panes
        .iter()
        .filter(|pane| pane.pane_id != leader_pane_id && is_agent(&pane.pane_id))
        .filter_map(|pane| {
            let label = pane.label.as_deref()?.trim();
            (!label.is_empty()).then(|| (Some(pane.tab_id.as_str()) != leader_tab, label))
        })
        .collect();
    panes.sort_by_key(|(other_tab, _)| *other_tab);
    let mut out: Vec<String> = Vec::new();
    for (_, label) in panes {
        if !out.iter().any(|seen| seen == label) {
            out.push(label.to_owned());
        }
    }
    out
}

/// On-screen name of a role preset (or "custom") in the UI language; the
/// key sent to ``herdr-turns`` stays the ASCII preset key.
pub(super) fn team_role_label(language: crate::config::UiLanguage, role: usize) -> &'static str {
    use crate::i18n::Msg;
    let msg = match role {
        0 => Msg::TeamRoleAuto,
        1 => Msg::TeamRoleImpl,
        2 => Msg::TeamRoleReview,
        3 => Msg::TeamRoleTest,
        4 => Msg::TeamRoleResearch,
        _ => Msg::TeamRoleCustom,
    };
    crate::i18n::t(language, msg)
}

/// The role key a member row stands for.
pub(super) fn team_row_role_key(row: &ClientTeamMemberRow) -> String {
    match TEAM_ROLE_PRESETS.get(row.role) {
        Some((key, _)) => (*key).to_owned(),
        None => row.custom_role.as_str().trim().to_owned(),
    }
}

/// Cycle a row's pane to the next/previous candidate not used by another row.
pub(super) fn cycle_team_pane(
    candidates: &[String],
    rows: &[ClientTeamMemberRow],
    row: usize,
    forward: bool,
) -> Option<String> {
    if candidates.is_empty() {
        return None;
    }
    let current = rows
        .get(row)
        .and_then(|r| candidates.iter().position(|c| *c == r.pane));
    let taken = |name: &str| {
        rows.iter()
            .enumerate()
            .any(|(i, other)| i != row && other.pane == name)
    };
    let len = candidates.len();
    let start = current.unwrap_or(if forward { len - 1 } else { 0 });
    (1..=len)
        .map(|step| {
            if forward {
                (start + step) % len
            } else {
                (start + len - step % len) % len
            }
        })
        .map(|index| &candidates[index])
        .find(|name| !taken(name))
        .cloned()
}

/// Set a row's role preset; presets also set read/write, custom keeps the
/// safe default (write) until the user flips it.
pub(super) fn set_team_role(row: &mut ClientTeamMemberRow, role: usize) {
    row.role = role.min(TEAM_ROLE_CUSTOM);
    row.write = TEAM_ROLE_PRESETS
        .get(row.role)
        .is_none_or(|(_, write)| *write);
}

pub(super) fn new_team_row(pane: String) -> ClientTeamMemberRow {
    let mut row = ClientTeamMemberRow {
        pane,
        role: 0,
        custom_role: TextEditor::default(),
        write: true,
    };
    set_team_role(&mut row, 0);
    row
}

/// Check the team form; returns ``(goal, steps, PANE=ROLE:MODE specs)``.
pub(super) fn validate_team_form(
    goal: &str,
    steps: &str,
    rows: &[ClientTeamMemberRow],
    candidates: &[String],
) -> Result<(String, u32, Vec<String>), String> {
    let goal = goal.trim();
    if goal.is_empty() {
        return Err("goal is required".into());
    }
    let steps = steps
        .trim()
        .parse::<u32>()
        .ok()
        .filter(|steps| (TEAM_STEPS_MIN..=TEAM_STEPS_MAX).contains(steps))
        .ok_or_else(|| format!("steps must be {TEAM_STEPS_MIN}-{TEAM_STEPS_MAX}"))?;
    if candidates.is_empty() || rows.is_empty() {
        return Err("no other pane runs an AI agent; start one first".into());
    }
    let mut specs = Vec::new();
    let mut roles: Vec<String> = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        let n = index + 1;
        if !candidates.contains(&row.pane) {
            return Err(format!("member {n}: pick an AI pane"));
        }
        if rows[..index].iter().any(|other| other.pane == row.pane) {
            return Err(format!("member {n}: {} is already in the team", row.pane));
        }
        let role = team_row_role_key(row);
        let valid_key = role.len() <= TEAM_ROLE_KEY_MAX
            && role.chars().next().is_some_and(|c| c.is_ascii_lowercase())
            && role
                .chars()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-' || c == '_');
        if !valid_key {
            return Err(format!(
                "member {n}: role must be lowercase letters, digits, - or _ (e.g. legal)"
            ));
        }
        if role == "leader" {
            return Err(format!("member {n}: role 'leader' is this pane"));
        }
        if role != TEAM_ROLE_AUTO && roles.contains(&role) {
            return Err(format!("member {n}: role {role} is used twice"));
        }
        let mode = if row.write { "write" } else { "read" };
        specs.push(format!("{}={role}:{mode}", row.pane));
        roles.push(role);
    }
    Ok((goal.to_owned(), steps, specs))
}

/// Build ``herdr-turns turn-team start --daemon`` for the form.
pub(super) fn build_team_start_launch(
    pane_id: &str,
    workdir: &Path,
    leader: &str,
    goal: &str,
    steps: u32,
    members: &[String],
    program: &str,
) -> StartTurnsLaunch {
    let mut args = vec![
        "turn-team".to_owned(),
        "start".to_owned(),
        format!("--leader={leader}"),
    ];
    args.extend(members.iter().map(|spec| format!("--member={spec}")));
    args.push(format!("--goal={goal}"));
    args.push(format!("--steps={steps}"));
    args.push("--daemon".to_owned());
    StartTurnsLaunch {
        program: program.to_owned(),
        args,
        env: vec![
            ("HERDR_ENV".into(), "1".into()),
            ("HERDR_PANE_ID".into(), pane_id.to_owned()),
        ],
        workdir: workdir.to_path_buf(),
    }
}

/// Tab order of the team form: goal, steps, then each row's pane/role/mode.
pub(super) fn next_team_field(field: ClientStartTurnsField, rows: usize) -> ClientStartTurnsField {
    use ClientStartTurnsField::*;
    match field {
        Goal => Turns,
        Turns | Reports if rows > 0 => MemberPane(0),
        MemberPane(i) => MemberRole(i),
        MemberRole(i) => MemberMode(i),
        MemberMode(i) if i + 1 < rows => MemberPane(i + 1),
        _ => Goal,
    }
}

/// ←/→ (or a click on ◀ ▶) on a focused member field: cycle the pane or
/// role, or flip read/write.
pub(super) fn step_team_field(start: &mut ClientStartTurnsOverlay, forward: bool) {
    match start.focused {
        ClientStartTurnsField::MemberPane(i) => {
            if let Some(pane) = cycle_team_pane(&start.team_candidates, &start.team, i, forward) {
                if let Some(row) = start.team.get_mut(i) {
                    row.pane = pane;
                }
            }
        }
        ClientStartTurnsField::MemberRole(i) => {
            if let Some(row) = start.team.get_mut(i) {
                let count = TEAM_ROLE_CUSTOM + 1;
                let next = if forward {
                    (row.role + 1) % count
                } else {
                    (row.role + count - 1) % count
                };
                set_team_role(row, next);
            }
        }
        ClientStartTurnsField::MemberMode(i) => {
            if let Some(row) = start.team.get_mut(i) {
                row.write = !row.write;
            }
        }
        _ => return,
    }
    start.error = None;
}

/// The text editor behind the focused field, if it is a text field.
fn focused_start_turns_editor(start: &mut ClientStartTurnsOverlay) -> Option<&mut TextEditor> {
    match start.focused {
        ClientStartTurnsField::Goal => Some(&mut start.goal),
        ClientStartTurnsField::Turns => Some(&mut start.turns),
        ClientStartTurnsField::Reports => Some(&mut start.reports),
        ClientStartTurnsField::MemberRole(i) => start
            .team
            .get_mut(i)
            .filter(|row| row.role == TEAM_ROLE_CUSTOM)
            .map(|row| &mut row.custom_role),
        ClientStartTurnsField::MemberPane(_) | ClientStartTurnsField::MemberMode(_) => None,
    }
}

/// Pick a sensible default dialog partner: another agent pane in the same
/// tab, then any other pane in the tab, then any other agent pane.
pub(super) fn default_dialog_target(
    snapshot: &crate::protocol::ClientShellSnapshot,
    pane_id: &str,
) -> Option<String> {
    let me = snapshot.panes.iter().find(|pane| pane.pane_id == pane_id)?;
    let is_agent = |id: &str| {
        snapshot.agents.iter().any(|agent| {
            agent.pane_id == id
                && agent
                    .agent
                    .as_deref()
                    .is_some_and(|kind| !kind.trim().is_empty())
        })
    };
    let others = || {
        snapshot
            .panes
            .iter()
            .filter(move |pane| pane.pane_id != pane_id && pane.label.is_some())
    };
    others()
        .find(|pane| pane.tab_id == me.tab_id && is_agent(&pane.pane_id))
        .or_else(|| others().find(|pane| pane.tab_id == me.tab_id))
        .or_else(|| others().find(|pane| is_agent(&pane.pane_id)))
        .and_then(|pane| pane.label.clone())
}

pub(super) fn build_start_turns_launch(
    pane_id: &str,
    workdir: &Path,
    goal: &str,
    turns: u32,
    program: &str,
) -> StartTurnsLaunch {
    StartTurnsLaunch {
        program: program.to_owned(),
        args: vec![
            "--from-here".into(),
            "--daemon".into(),
            "--turns".into(),
            turns.to_string(),
            "--goal".into(),
            goal.to_owned(),
            "--workdir".into(),
            workdir.display().to_string(),
        ],
        env: vec![
            ("HERDR_ENV".into(), "1".into()),
            ("HERDR_PANE_ID".into(), pane_id.to_owned()),
        ],
        workdir: workdir.to_path_buf(),
    }
}

/// Build ``herdr-turns turn-run TURNS,goal`` without slash commands.
pub(super) fn build_hub_turn_run_launch(
    pane_id: &str,
    workdir: &Path,
    goal: &str,
    turns: u32,
    program: &str,
) -> StartTurnsLaunch {
    StartTurnsLaunch {
        program: program.to_owned(),
        args: vec![
            "turn-run".into(),
            format_turn_run_spec(turns, goal),
            "--notes-dir".into(),
            workdir.join("hub-notes").display().to_string(),
        ],
        env: vec![
            ("HERDR_ENV".into(), "1".into()),
            ("HERDR_PANE_ID".into(), pane_id.to_owned()),
        ],
        workdir: workdir.to_path_buf(),
    }
}

/// Build ``herdr-turns turn-spawn TURNS,goal --reports N``: split the lone
/// pane, start the same agent kind in N report panes, then run the hub.
pub(super) fn build_turn_spawn_launch(
    pane_id: &str,
    workdir: &Path,
    goal: &str,
    turns: u32,
    reports: u32,
    program: &str,
) -> StartTurnsLaunch {
    StartTurnsLaunch {
        program: program.to_owned(),
        args: vec![
            "turn-spawn".into(),
            format_turn_run_spec(turns, goal),
            "--reports".into(),
            reports.to_string(),
            "--notes-dir".into(),
            workdir.join("hub-notes").display().to_string(),
        ],
        env: vec![
            ("HERDR_ENV".into(), "1".into()),
            ("HERDR_PANE_ID".into(), pane_id.to_owned()),
        ],
        workdir: workdir.to_path_buf(),
    }
}

/// Build ``herdr-turns turn-stop --notes-dir <workdir>/hub-notes``.
pub(super) fn build_turn_stop_launch(
    pane_id: &str,
    workdir: &Path,
    program: &str,
) -> StartTurnsLaunch {
    StartTurnsLaunch {
        program: program.to_owned(),
        args: vec![
            "turn-stop".into(),
            "--notes-dir".into(),
            workdir.join("hub-notes").display().to_string(),
        ],
        env: vec![
            ("HERDR_ENV".into(), "1".into()),
            ("HERDR_PANE_ID".into(), pane_id.to_owned()),
        ],
        workdir: workdir.to_path_buf(),
    }
}

pub(super) fn build_turn_init_launch(
    pane_id: &str,
    workdir: &Path,
    program: &str,
) -> StartTurnsLaunch {
    StartTurnsLaunch {
        program: program.to_owned(),
        args: vec!["turn-init".into()],
        env: vec![
            ("HERDR_ENV".into(), "1".into()),
            ("HERDR_PANE_ID".into(), pane_id.to_owned()),
        ],
        workdir: workdir.to_path_buf(),
    }
}

/// Tab order; the report-count field only exists in spawn mode.
pub(super) fn next_start_turns_field(
    mode: ClientStartTurnsMode,
    field: ClientStartTurnsField,
) -> ClientStartTurnsField {
    match (field, mode) {
        (ClientStartTurnsField::Goal, _) => ClientStartTurnsField::Turns,
        (
            ClientStartTurnsField::Turns,
            ClientStartTurnsMode::Spawn | ClientStartTurnsMode::Dialog,
        ) => ClientStartTurnsField::Reports,
        _ => ClientStartTurnsField::Goal,
    }
}

fn format_turn_run_spec(turns: u32, goal: &str) -> String {
    // Prefer quoted form so commas in the goal stay inside the goal field.
    // Parser does not support escaped quotes; replace " with '.
    let safe = goal.replace('"', "'");
    format!("{turns},\"{safe}\"")
}

#[derive(Debug)]
pub(super) struct PendingTeamResume {
    pub(super) pane_id: String,
    pub(super) run_dir: PathBuf,
    pub(super) reply: Option<PathBuf>,
    pub(super) receiver: mpsc::Receiver<Result<(), String>>,
}

fn write_team_resume_reply(resume: &ClientTeamResume, reply: &str) -> io::Result<PathBuf> {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let path = resume
        .run_dir
        .join(format!("owner-reply-{}-{nanos}.txt", std::process::id()));
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.open(&path)?;
    let written = file.write_all(reply.as_bytes());
    drop(file);
    if let Err(error) = written {
        let _ = fs::remove_file(&path);
        return Err(error);
    }
    Ok(path)
}

fn prepare_team_resume_reply(
    resume: &ClientTeamResume,
    reply: &str,
    retained: Option<&Path>,
) -> io::Result<Option<PathBuf>> {
    if !resume.is_asking() || reply.trim().is_empty() {
        return Ok(None);
    }
    if let Some(path) =
        retained.filter(|path| fs::read_to_string(path).is_ok_and(|text| text == reply))
    {
        return Ok(Some(path.to_path_buf()));
    }
    write_team_resume_reply(resume, reply).map(Some)
}

/// Resolve a bare helper name (``herdr-turns``) to the copy installed next to
/// the running herdr binary, falling back to a ``PATH`` lookup. The installer
/// puts both in the same directory, but GUI launchers and service managers
/// often start herdr without that directory on ``PATH``.
fn resolve_turns_program(program: &str) -> std::path::PathBuf {
    let bare = std::path::Path::new(program);
    if bare.components().count() == 1 {
        if let Some(sibling) = std::env::current_exe()
            .ok()
            .and_then(|exe| exe.parent().map(|dir| dir.join(program)))
            .filter(|path| path.is_file())
        {
            return sibling;
        }
    }
    bare.to_path_buf()
}

fn start_turns_spawn_error(program: &str, err: &std::io::Error) -> String {
    if err.kind() == std::io::ErrorKind::NotFound {
        format!(
            "failed to start {program}: {err} — install the herdr-turns helpers next to herdr \
             (rerun install.sh) and make sure python3 is on PATH"
        )
    } else {
        format!("failed to start {program}: {err}")
    }
}

fn start_turns_command(launch: &StartTurnsLaunch) -> Command {
    let mut command = Command::new(resolve_turns_program(&launch.program));
    command
        .args(&launch.args)
        .envs(launch.env.iter().cloned())
        .current_dir(&launch.workdir)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        command.process_group(0);
    }
    command
}

fn spawn_start_turns_launch(launch: &StartTurnsLaunch) -> Result<(), String> {
    let mut command = start_turns_command(launch);
    let mut child = command
        .spawn()
        .map_err(|err| start_turns_spawn_error(&launch.program, &err))?;
    // Reap the launcher when it exits so it does not linger as a zombie for
    // the client's lifetime (turn-spawn / turn-stop exit quickly).
    std::thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(())
}

fn run_team_resume_launcher(launch: &StartTurnsLaunch) -> Result<(), String> {
    let output = start_turns_command(launch)
        .env("HERDR_TURNS_WAIT_FOR_TEAM_START", "1")
        .stderr(Stdio::piped())
        .output()
        .map_err(|err| start_turns_spawn_error(&launch.program, &err))?;
    if !output.status.success() {
        let detail = String::from_utf8_lossy(&output.stderr);
        let detail = detail.trim();
        return Err(if detail.is_empty() {
            output.status.to_string()
        } else {
            detail.to_owned()
        });
    }
    Ok(())
}

fn pane_workdir(state: &ClientShellState, pane_id: &str) -> String {
    state
        .snapshot
        .as_deref()
        .and_then(|snapshot| {
            snapshot
                .panes
                .iter()
                .find(|pane| pane.pane_id == pane_id)
                .and_then(|pane| pane.foreground_cwd.clone().or_else(|| pane.cwd.clone()))
        })
        .or_else(|| {
            state.snapshot.as_deref().and_then(|snapshot| {
                let workspace_id = snapshot
                    .panes
                    .iter()
                    .find(|pane| pane.pane_id == pane_id)
                    .map(|pane| pane.workspace_id.as_str())?;
                snapshot
                    .workspaces
                    .iter()
                    .find(|workspace| workspace.workspace_id == workspace_id)
                    .map(|workspace| workspace.new_workspace_cwd.clone())
                    .filter(|cwd| !cwd.is_empty())
            })
        })
        .unwrap_or_else(|| {
            std::env::current_dir()
                .map(|path| path.display().to_string())
                .unwrap_or_else(|_| ".".into())
        })
}

impl ClientShellState {
    pub(super) fn open_start_turns_overlay(&mut self, pane_id: String, mode: ClientStartTurnsMode) {
        let workdir = pane_workdir(self, &pane_id);
        let default_turns = match mode {
            ClientStartTurnsMode::FromHere => START_TURNS_DEFAULT,
            ClientStartTurnsMode::LeaderHub | ClientStartTurnsMode::Spawn => 3,
            ClientStartTurnsMode::Dialog => DIALOG_ROUNDS_DEFAULT,
            ClientStartTurnsMode::Team => TEAM_STEPS_DEFAULT,
            ClientStartTurnsMode::TeamResume => TEAM_EXTRA_STEPS_DEFAULT,
        };
        let (team_candidates, team_leader) = if mode == ClientStartTurnsMode::Team {
            let snapshot = self.snapshot.as_deref();
            let leader = snapshot
                .and_then(|snapshot| snapshot.panes.iter().find(|pane| pane.pane_id == pane_id))
                .and_then(|pane| pane.label.clone())
                .unwrap_or_else(|| pane_id.clone());
            let candidates = snapshot
                .map(|snapshot| team_candidates(snapshot, &pane_id))
                .unwrap_or_default();
            (candidates, leader)
        } else {
            (Vec::new(), String::new())
        };
        let team: Vec<ClientTeamMemberRow> = team_candidates
            .first()
            .cloned()
            .map(new_team_row)
            .into_iter()
            .collect();
        let third = if mode == ClientStartTurnsMode::Dialog {
            self.snapshot
                .as_deref()
                .and_then(|snapshot| default_dialog_target(snapshot, &pane_id))
                .unwrap_or_default()
        } else {
            SPAWN_REPORTS_DEFAULT.to_string()
        };
        self.overlay = Some(ClientShellOverlay::StartTurns(ClientStartTurnsOverlay {
            pane_id,
            workdir,
            mode,
            goal: TextEditor::default(),
            turns: TextEditor::new(&default_turns.to_string(), true),
            reports: TextEditor::new(&third, true),
            focused: ClientStartTurnsField::Goal,
            error: None,
            starting: false,
            team,
            team_candidates,
            team_leader,
            team_resume: None,
            team_resume_reply: None,
        }));
    }

    pub(super) fn open_team_resume_overlay(&mut self, pane_id: String, resume: ClientTeamResume) {
        self.open_start_turns_overlay(pane_id, ClientStartTurnsMode::TeamResume);
        if let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() {
            let steps = TEAM_EXTRA_STEPS_DEFAULT.min(TEAM_STEPS_MAX - resume.completed_steps);
            start.turns = TextEditor::new(&steps.to_string(), true);
            start.focused = ClientStartTurnsField::Turns;
            let pending = self.pending_team_resume.as_ref().filter(|pending| {
                pending.pane_id == start.pane_id && pending.run_dir == resume.run_dir
            });
            start.starting = pending.is_some();
            if resume.is_asking() {
                let retained = self
                    .retained_team_reply
                    .as_ref()
                    .filter(|(run_dir, _)| *run_dir == resume.run_dir)
                    .map(|(_, reply)| reply);
                if let Some(file) = pending
                    .and_then(|pending| pending.reply.as_ref())
                    .or(retained)
                {
                    if let Ok(reply) = fs::read_to_string(file) {
                        start.goal = TextEditor::new(&reply, false);
                        start.team_resume_reply = Some(file.clone());
                    }
                }
            }
            start.team_resume = Some(resume);
        }
    }

    /// Add a member row with the first free agent pane.
    pub(super) fn add_team_member(&mut self) {
        let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() else {
            return;
        };
        if start.starting || start.mode != ClientStartTurnsMode::Team {
            return;
        }
        let free = start
            .team_candidates
            .iter()
            .find(|name| !start.team.iter().any(|row| row.pane == **name))
            .cloned();
        match free {
            Some(pane) => {
                start.team.push(new_team_row(pane));
                start.focused = ClientStartTurnsField::MemberPane(start.team.len() - 1);
                start.error = None;
            }
            None => start.error = Some("no other free AI pane to add".into()),
        }
    }

    pub(super) fn remove_team_member(&mut self, index: usize) {
        let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() else {
            return;
        };
        if start.starting || start.team.len() <= 1 || index >= start.team.len() {
            return;
        }
        start.team.remove(index);
        start.focused = ClientStartTurnsField::MemberPane(index.min(start.team.len() - 1));
        start.error = None;
    }

    /// Move the team-form focus by *delta* member rows (mouse wheel).
    pub(super) fn scroll_team_members(&mut self, delta: isize) {
        let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() else {
            return;
        };
        if start.starting || start.mode != ClientStartTurnsMode::Team || start.team.is_empty() {
            return;
        }
        let last = start.team.len() as isize - 1;
        let current = match start.focused {
            ClientStartTurnsField::MemberPane(i)
            | ClientStartTurnsField::MemberRole(i)
            | ClientStartTurnsField::MemberMode(i) => i as isize,
            _ if delta > 0 => -1,
            _ => start.team.len() as isize,
        };
        let next = (current + delta).clamp(0, last) as usize;
        start.focused = ClientStartTurnsField::MemberPane(next);
    }

    /// Apply a click on the team form.
    pub(super) fn click_team_hit(&mut self, hit: ClientTeamHit) {
        use ClientStartTurnsField::*;
        match hit {
            ClientTeamHit::Add => return self.add_team_member(),
            ClientTeamHit::Remove(i) => return self.remove_team_member(i),
            _ => {}
        }
        let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() else {
            return;
        };
        if start.starting {
            return;
        }
        let (field, step) = match hit {
            ClientTeamHit::PanePrev(i) => (MemberPane(i), -1),
            ClientTeamHit::Pane(i) => (MemberPane(i), 0),
            ClientTeamHit::PaneNext(i) => (MemberPane(i), 1),
            ClientTeamHit::RolePrev(i) => (MemberRole(i), -1),
            ClientTeamHit::Role(i) => (MemberRole(i), 0),
            ClientTeamHit::RoleNext(i) => (MemberRole(i), 1),
            ClientTeamHit::Mode(i) => (MemberMode(i), 1),
            ClientTeamHit::Add | ClientTeamHit::Remove(_) => return,
        };
        start.focused = field;
        if step != 0 {
            step_team_field(start, step > 0);
        }
    }

    pub(super) fn run_turn_init(&mut self, pane_id: String, outcome: &mut ClientShellInput) {
        let workdir = PathBuf::from(pane_workdir(self, &pane_id));
        let launch = build_turn_init_launch(&pane_id, &workdir, "herdr-turns");
        match spawn_start_turns_launch(&launch) {
            Ok(()) => {
                outcome.repaint = true;
            }
            Err(error) => {
                self.set_endpoint_error(error);
                outcome.repaint = true;
            }
        }
    }

    pub(super) fn run_turn_stop(&mut self, pane_id: String, outcome: &mut ClientShellInput) {
        let workdir = PathBuf::from(pane_workdir(self, &pane_id));
        let launch = build_turn_stop_launch(&pane_id, &workdir, "herdr-turns");
        if let Err(error) = spawn_start_turns_launch(&launch) {
            self.set_endpoint_error(error);
        }
        outcome.repaint = true;
    }

    pub(super) fn run_turn_dialog_stop(&mut self, pane_id: String, outcome: &mut ClientShellInput) {
        let workdir = PathBuf::from(pane_workdir(self, &pane_id));
        let launch = build_dialog_stop_launch(&pane_id, &workdir, "herdr-turns");
        if let Err(error) = spawn_start_turns_launch(&launch) {
            self.set_endpoint_error(error);
        }
        outcome.repaint = true;
    }

    pub(super) fn run_team_stop(&mut self, pane_id: String, outcome: &mut ClientShellInput) {
        let workdir = PathBuf::from(pane_workdir(self, &pane_id));
        let launch = build_team_stop_launch(&pane_id, &workdir, "herdr-turns");
        if let Err(error) = spawn_start_turns_launch(&launch) {
            self.set_endpoint_error(error);
        }
        outcome.repaint = true;
    }

    pub(super) fn insert_start_turns_overlay_text(&mut self, text: &str) -> bool {
        let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() else {
            return false;
        };
        if start.starting {
            return true;
        }
        if let Some(editor) = focused_start_turns_editor(start) {
            editor.insert(text);
            start.error = None;
            return true;
        }
        // Picker fields: "+" adds a member, "-" removes this one, space flips.
        let row = match start.focused {
            ClientStartTurnsField::MemberPane(i)
            | ClientStartTurnsField::MemberRole(i)
            | ClientStartTurnsField::MemberMode(i) => i,
            _ => return true,
        };
        match text {
            "+" => self.add_team_member(),
            "-" => self.remove_team_member(row),
            " " => step_team_field(start, true),
            _ => {}
        }
        true
    }

    pub(super) fn route_start_turns_overlay_key(
        &mut self,
        key: &crate::input::TerminalKey,
        outcome: &mut ClientShellInput,
    ) -> bool {
        let Some(ClientShellOverlay::StartTurns(_)) = self.overlay.as_ref() else {
            return false;
        };
        let starting = matches!(
            self.overlay,
            Some(ClientShellOverlay::StartTurns(ClientStartTurnsOverlay {
                starting: true,
                ..
            }))
        );
        let is_resume = matches!(
            self.overlay,
            Some(ClientShellOverlay::StartTurns(ClientStartTurnsOverlay {
                mode: ClientStartTurnsMode::TeamResume,
                ..
            }))
        );
        if !starting {
            if let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() {
                let (code, _) = crate::config::normalize_key_combo((key.code, key.modifiers));
                let picker = matches!(
                    start.focused,
                    ClientStartTurnsField::MemberPane(_)
                        | ClientStartTurnsField::MemberRole(_)
                        | ClientStartTurnsField::MemberMode(_)
                );
                // Up/Down always cycle a member field (also out of a custom
                // role being typed); Left/Right cycle when it is a picker.
                if picker
                    && key.kind != crossterm::event::KeyEventKind::Release
                    && (matches!(code, KeyCode::Up | KeyCode::Down)
                        || (focused_start_turns_editor(start).is_none()
                            && matches!(code, KeyCode::Left | KeyCode::Right)))
                {
                    step_team_field(start, matches!(code, KeyCode::Right | KeyCode::Down));
                    outcome.repaint = true;
                    return true;
                }
                if let Some(editor) = focused_start_turns_editor(start) {
                    if let Some(content_changed) = editor.handle_key(key) {
                        if content_changed {
                            start.error = None;
                        }
                        outcome.repaint = true;
                        return true;
                    }
                }
            }
        }
        let (code, _modifiers) = crate::config::normalize_key_combo((key.code, key.modifiers));
        match code {
            KeyCode::Esc if !starting || is_resume => {
                self.overlay = None;
                outcome.repaint = true;
            }
            KeyCode::Tab if !starting => {
                if let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() {
                    start.focused = if let Some(resume) = &start.team_resume {
                        if resume.is_asking() && start.focused == ClientStartTurnsField::Turns {
                            ClientStartTurnsField::Goal
                        } else {
                            ClientStartTurnsField::Turns
                        }
                    } else if start.mode == ClientStartTurnsMode::Team {
                        next_team_field(start.focused, start.team.len())
                    } else {
                        next_start_turns_field(start.mode, start.focused)
                    };
                }
                outcome.repaint = true;
            }
            KeyCode::Enter => self.submit_start_turns(outcome),
            _ => {}
        }
        true
    }

    pub(super) fn focus_start_turns_field(&mut self, field: ClientStartTurnsField) {
        if let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() {
            let allowed = match field {
                ClientStartTurnsField::Goal => start
                    .team_resume
                    .as_ref()
                    .is_none_or(ClientTeamResume::is_asking),
                ClientStartTurnsField::Turns => true,
                ClientStartTurnsField::Reports => matches!(
                    start.mode,
                    ClientStartTurnsMode::Spawn | ClientStartTurnsMode::Dialog
                ),
                ClientStartTurnsField::MemberPane(i)
                | ClientStartTurnsField::MemberRole(i)
                | ClientStartTurnsField::MemberMode(i) => {
                    start.mode == ClientStartTurnsMode::Team && i < start.team.len()
                }
            };
            if !start.starting && allowed {
                start.focused = field;
            }
        }
    }

    pub(super) fn submit_start_turns(&mut self, outcome: &mut ClientShellInput) {
        let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() else {
            return;
        };
        if start.starting {
            return;
        }
        let goal = start.goal.to_string();
        let turns = start.turns.to_string();
        let pane_id = start.pane_id.clone();
        let workdir = PathBuf::from(&start.workdir);
        let mode = start.mode;
        if let Some(resume) = start.team_resume.as_ref() {
            let language = self.config.language;
            let result = (|| {
                if self.pending_team_resume.is_some() {
                    return Err(t(language, Msg::TeamResumeAlreadyStarting).to_owned());
                }
                let record = SavedTeamRun::read(&resume.run_dir, &pane_id)
                    .and_then(|record| record.resumable(resume.run_dir.clone()));
                if record.as_ref() != Some(resume) {
                    return Err(t(language, Msg::TeamResumeUnavailable).to_owned());
                }
                let steps = validate_team_resume_steps(&turns, resume.completed_steps).ok_or_else(
                    || {
                        format!(
                            "{} 1–{}",
                            t(language, Msg::TeamExtraStepsRange),
                            TEAM_STEPS_MAX - resume.completed_steps
                        )
                    },
                )?;
                let reply =
                    prepare_team_resume_reply(resume, &goal, start.team_resume_reply.as_deref())
                        .map_err(|err| {
                            format!("{} ({err})", t(language, Msg::TeamReplyWriteFailed))
                        })?;
                let launch = build_team_resume_launch(
                    &pane_id,
                    &workdir,
                    &resume.run_dir,
                    steps,
                    reply.as_deref(),
                );
                Ok((launch, reply))
            })();
            match result {
                Ok((launch, reply)) => {
                    let (sender, receiver) = mpsc::channel();
                    start.starting = true;
                    start.error = None;
                    start.team_resume_reply = reply.clone();
                    self.pending_team_resume = Some(PendingTeamResume {
                        pane_id,
                        run_dir: resume.run_dir.clone(),
                        reply,
                        receiver,
                    });
                    self.deferred_team_resume_notice
                        .take_if(|(run_dir, _)| *run_dir == resume.run_dir);
                    std::thread::spawn(move || {
                        let _ = sender.send(run_team_resume_launcher(&launch));
                    });
                    outcome.repaint = true;
                }
                Err(error) => {
                    start.error = Some(error);
                    outcome.repaint = true;
                }
            }
            return;
        }
        if mode == ClientStartTurnsMode::Team {
            let leader = start.team_leader.clone();
            match validate_team_form(&goal, &turns, &start.team, &start.team_candidates) {
                Ok((goal, steps, members)) => {
                    let launch = build_team_start_launch(
                        &pane_id,
                        &workdir,
                        &leader,
                        &goal,
                        steps,
                        &members,
                        "herdr-turns",
                    );
                    self.launch_start_turns(&launch, outcome);
                }
                Err(error) => {
                    start.error = Some(error);
                    outcome.repaint = true;
                }
            }
            return;
        }
        if mode == ClientStartTurnsMode::Dialog {
            let target = start.reports.to_string();
            let own_label = self
                .snapshot
                .as_deref()
                .and_then(|snapshot| snapshot.panes.iter().find(|pane| pane.pane_id == pane_id))
                .and_then(|pane| pane.label.clone());
            let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() else {
                return;
            };
            let (topic, rounds, target) =
                match validate_dialog_form(&goal, &turns, &target, own_label.as_deref()) {
                    Ok(valid) => valid,
                    Err(error) => {
                        start.error = Some(error);
                        outcome.repaint = true;
                        return;
                    }
                };
            let launch = build_pane_dialog_launch(
                &pane_id,
                &workdir,
                &topic,
                rounds,
                &target,
                "herdr-turns",
            );
            self.launch_start_turns(&launch, outcome);
            return;
        }
        // Validate in on-screen order: goal, turns, then reports.
        let (goal, turns) = match validate_start_turns_form(&goal, &turns) {
            Ok(valid) => valid,
            Err(error) => {
                start.error = Some(error);
                outcome.repaint = true;
                return;
            }
        };
        let reports = if mode == ClientStartTurnsMode::Spawn {
            match validate_spawn_reports(&start.reports.to_string()) {
                Ok(reports) => reports,
                Err(error) => {
                    start.error = Some(error);
                    outcome.repaint = true;
                    return;
                }
            }
        } else {
            SPAWN_REPORTS_DEFAULT
        };
        let launch = match mode {
            ClientStartTurnsMode::FromHere => {
                build_start_turns_launch(&pane_id, &workdir, &goal, turns, "herdr-turns")
            }
            ClientStartTurnsMode::LeaderHub => {
                build_hub_turn_run_launch(&pane_id, &workdir, &goal, turns, "herdr-turns")
            }
            ClientStartTurnsMode::Spawn => {
                build_turn_spawn_launch(&pane_id, &workdir, &goal, turns, reports, "herdr-turns")
            }
            ClientStartTurnsMode::Dialog
            | ClientStartTurnsMode::Team
            | ClientStartTurnsMode::TeamResume => return,
        };
        self.launch_start_turns(&launch, outcome);
    }

    fn launch_start_turns(&mut self, launch: &StartTurnsLaunch, outcome: &mut ClientShellInput) {
        let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() else {
            return;
        };
        start.starting = true;
        start.error = None;
        outcome.repaint = true;
        match spawn_start_turns_launch(launch) {
            Ok(()) => {
                self.overlay = None;
                outcome.repaint = true;
            }
            Err(error) => {
                if let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() {
                    start.starting = false;
                    start.error = Some(error);
                }
                outcome.repaint = true;
            }
        }
    }

    pub(super) fn poll_team_resume_launch(&mut self, now: std::time::Instant) -> bool {
        let visible_resume = match self.overlay.as_ref() {
            Some(ClientShellOverlay::StartTurns(start)) => start.team_resume.as_ref(),
            _ => None,
        };
        let deferred = self
            .deferred_team_resume_notice
            .take_if(|(run_dir, _)| visible_resume.is_none_or(|run| run.run_dir != *run_dir));
        let queued = deferred.is_some();
        if let Some((_, event)) = deferred {
            self.queue_team_resume_notice(event, now);
        }
        let Some(pending) = self.pending_team_resume.as_ref() else {
            return queued;
        };
        let result = match pending.receiver.try_recv() {
            Ok(result) => result,
            Err(mpsc::TryRecvError::Empty) => return queued,
            Err(mpsc::TryRecvError::Disconnected) => Err(String::new()),
        };
        let pending = self
            .pending_team_resume
            .take()
            .expect("polled pending launch");
        let form = match self.overlay.as_mut() {
            Some(ClientShellOverlay::StartTurns(start))
                if start.pane_id == pending.pane_id
                    && start
                        .team_resume
                        .as_ref()
                        .is_some_and(|run| run.run_dir == pending.run_dir) =>
            {
                Some(start)
            }
            _ => None,
        };
        let (title, body, defer) = match result {
            Ok(()) => {
                if form.is_some() {
                    self.overlay = None;
                }
                self.retained_team_reply
                    .take_if(|(run_dir, _)| *run_dir == pending.run_dir);
                (
                    t(self.config.language, Msg::TeamResumeSucceeded),
                    pending
                        .run_dir
                        .file_name()
                        .map(|name| name.to_string_lossy().into_owned()),
                    false,
                )
            }
            Err(error) => {
                let title = t(self.config.language, Msg::TeamResumeFailed);
                let body = (!error.is_empty()).then_some(error);
                if let Some(reply) = pending.reply {
                    self.retained_team_reply = Some((pending.run_dir.clone(), reply));
                }
                let message = body
                    .as_ref()
                    .map_or_else(|| title.to_owned(), |error| format!("{title} ({error})"));
                let defer = form.is_some();
                if let Some(start) = form {
                    start.starting = false;
                    start.error = Some(message.clone());
                }
                if self.active_endpoint_id.is_local() {
                    self.set_endpoint_error(message);
                }
                (title, body, defer)
            }
        };
        let event = SemanticNotification {
            kind: SemanticNotificationKind::Custom,
            title: title.to_owned(),
            body,
            sound: None,
            agent: None,
            workspace_id: None,
            tab_id: None,
            pane_id: None,
            position: None,
        };
        if defer {
            self.deferred_team_resume_notice = Some((pending.run_dir, event));
        } else {
            self.queue_team_resume_notice(event, now);
        }
        true
    }

    fn queue_team_resume_notice(&mut self, event: SemanticNotification, now: std::time::Instant) {
        self.pending_notifications.push(ClientPendingNotification {
            endpoint_id: ClientEndpointId::Local,
            event,
            deadline: now,
            expires_at: now,
            validate_state: false,
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validate_rejects_empty_goal_and_out_of_range_turns() {
        assert!(validate_start_turns_form("", "5").is_err());
        assert!(validate_start_turns_form("goal", "").is_err());
        assert!(validate_start_turns_form("goal", "0").is_err());
        assert!(validate_start_turns_form("goal", "11").is_err());
        assert!(validate_start_turns_form("goal", "abc").is_err());
        assert_eq!(
            validate_start_turns_form("  fix it  ", "5").unwrap(),
            ("fix it".into(), 5)
        );
    }

    #[test]
    fn build_launch_includes_daemon_flags_and_pane_env() {
        let launch = build_start_turns_launch(
            "w1:p1",
            Path::new("/repo"),
            "improve turns UX",
            3,
            "herdr-turns",
        );
        assert_eq!(launch.program, "herdr-turns");
        assert_eq!(
            launch.args,
            vec![
                "--from-here",
                "--daemon",
                "--turns",
                "3",
                "--goal",
                "improve turns UX",
                "--workdir",
                "/repo",
            ]
        );
        assert!(launch.env.iter().any(|(k, v)| k == "HERDR_ENV" && v == "1"));
        assert!(launch
            .env
            .iter()
            .any(|(k, v)| k == "HERDR_PANE_ID" && v == "w1:p1"));
        assert_eq!(launch.workdir, PathBuf::from("/repo"));
    }

    #[test]
    fn build_hub_turn_run_uses_turn_run_subcommand() {
        let launch = build_hub_turn_run_launch(
            "w1:p3",
            Path::new("/repo"),
            "ペイン間連携",
            3,
            "herdr-turns",
        );
        assert_eq!(launch.args[0], "turn-run");
        assert_eq!(launch.args[1], "3,\"ペイン間連携\"");
        assert!(launch.args.contains(&"--notes-dir".into()));
        assert!(launch
            .env
            .iter()
            .any(|(k, v)| k == "HERDR_PANE_ID" && v == "w1:p3"));
    }

    #[test]
    fn spawn_reports_validation_and_launch_args() {
        assert_eq!(validate_spawn_reports("3"), Ok(3));
        assert_eq!(validate_spawn_reports(" 7 "), Ok(7));
        assert_eq!(validate_spawn_reports("8"), Ok(8));
        assert!(validate_spawn_reports("0").is_err());
        assert!(validate_spawn_reports("x").is_err());
        let launch =
            build_turn_spawn_launch("w1:p1", Path::new("/repo"), "ship, it", 2, 5, "herdr-turns");
        assert_eq!(
            launch.args,
            vec![
                "turn-spawn".to_string(),
                "2,\"ship, it\"".to_string(),
                "--reports".to_string(),
                "5".to_string(),
                "--notes-dir".to_string(),
                "/repo/hub-notes".to_string(),
            ]
        );
        assert!(launch
            .env
            .contains(&("HERDR_PANE_ID".to_string(), "w1:p1".to_string())));
    }

    #[test]
    fn build_turn_stop_targets_hub_notes() {
        let launch = build_turn_stop_launch("w1:p1", Path::new("/repo"), "herdr-turns");
        assert_eq!(
            launch.args,
            vec![
                "turn-stop".to_string(),
                "--notes-dir".to_string(),
                "/repo/hub-notes".to_string(),
            ]
        );
    }

    #[test]
    fn tab_order_includes_reports_only_in_spawn_mode() {
        use ClientStartTurnsField::*;
        let spawn = ClientStartTurnsMode::Spawn;
        let hub = ClientStartTurnsMode::LeaderHub;
        assert_eq!(next_start_turns_field(spawn, Goal), Turns);
        assert_eq!(next_start_turns_field(spawn, Turns), Reports);
        assert_eq!(next_start_turns_field(spawn, Reports), Goal);
        assert_eq!(next_start_turns_field(hub, Turns), Goal);
    }

    #[test]
    fn dialog_validation_and_launch_args() {
        assert!(validate_dialog_form("", "3", "x", None).is_err());
        assert!(validate_dialog_form("t", "0", "x", None).is_err());
        assert!(validate_dialog_form("t", "21", "x", None).is_err());
        assert!(validate_dialog_form("t", "3", " ", None).is_err());
        assert!(validate_dialog_form("t", "3", "me", Some("me")).is_err());
        assert_eq!(
            validate_dialog_form(" t ", "20", " pane-2 ", Some("me")),
            Ok(("t".into(), 20, "pane-2".into()))
        );
        let launch = build_pane_dialog_launch(
            "w1:p1",
            Path::new("/repo"),
            "-leading dash",
            4,
            "reviewer",
            "herdr-turns",
        );
        assert_eq!(
            launch.args,
            vec![
                "turn-dialog".to_string(),
                "--to=reviewer".to_string(),
                "--rounds".to_string(),
                "4".to_string(),
                "--topic=-leading dash".to_string(),
                "--notes-dir".to_string(),
                "/repo/dialog-notes".to_string(),
                "--daemon".to_string(),
            ]
        );
        let team_stop = build_team_stop_launch("w1:p4", Path::new("/x"), "herdr-turns");
        assert_eq!(
            team_stop.args,
            vec!["turn-team".to_string(), "stop".to_string()]
        );
        let stop = build_dialog_stop_launch("w1:p2", Path::new("/elsewhere"), "herdr-turns");
        assert_eq!(stop.args, vec!["turn-dialog-stop".to_string()]);
        assert!(stop
            .env
            .contains(&("HERDR_PANE_ID".to_string(), "w1:p2".to_string())));
        use ClientStartTurnsField::*;
        let dialog = ClientStartTurnsMode::Dialog;
        assert_eq!(next_start_turns_field(dialog, Turns), Reports);
        assert_eq!(next_start_turns_field(dialog, Reports), Goal);
    }

    #[test]
    fn team_role_labels_follow_the_preset_order() {
        use crate::config::UiLanguage;
        let keys: Vec<_> = TEAM_ROLE_PRESETS.iter().map(|(key, _)| *key).collect();
        assert_eq!(keys, vec!["auto", "impl", "review", "test", "research"]);
        let ja: Vec<_> = (0..=TEAM_ROLE_CUSTOM)
            .map(|role| team_role_label(UiLanguage::Ja, role))
            .collect();
        assert_eq!(
            ja,
            vec!["おまかせ", "実装", "レビュー", "検証", "調査", "自由入力"]
        );
        assert_eq!(team_role_label(UiLanguage::En, 0), "auto");
        assert_eq!(team_role_label(UiLanguage::En, 1), "impl");
    }

    #[test]
    fn team_form_validation_launch_and_tab_order() {
        let candidates = vec!["a".to_string(), "b".to_string()];
        let mut rows = vec![new_team_row("a".into()), new_team_row("b".into())];
        // New rows default to auto, which may repeat across members.
        let (_, _, auto_specs) = validate_team_form("g", "4", &rows, &candidates).unwrap();
        assert_eq!(auto_specs, vec!["a=auto:write", "b=auto:write"]);
        set_team_role(&mut rows[0], 1);
        set_team_role(&mut rows[1], 2);
        let (goal, steps, specs) = validate_team_form(" g ", "4", &rows, &candidates).unwrap();
        assert_eq!((goal.as_str(), steps), ("g", 4));
        assert_eq!(specs, vec!["a=impl:write", "b=review:read"]);
        assert!(validate_team_form("g", "21", &rows, &candidates).is_err());
        assert!(validate_team_form("g", "4", &[], &candidates).is_err());
        let mut dup = rows.clone();
        dup[1].role = 1;
        assert!(validate_team_form("g", "4", &dup, &candidates)
            .unwrap_err()
            .contains("used twice"));
        let mut custom = rows.clone();
        set_team_role(&mut custom[1], TEAM_ROLE_CUSTOM);
        assert!(custom[1].write);
        custom[1].custom_role = TextEditor::new("leader", false);
        assert!(validate_team_form("g", "4", &custom, &candidates).is_err());
        custom[1].custom_role = TextEditor::new("legal-2", false);
        assert_eq!(
            validate_team_form("g", "4", &custom, &candidates)
                .unwrap()
                .2[1],
            "b=legal-2:write"
        );
        let mut gone = rows.clone();
        gone[1].pane = "z".into();
        assert!(validate_team_form("g", "4", &gone, &candidates).is_err());

        let launch = build_team_start_launch(
            "w1:p1",
            Path::new("/repo"),
            "lead",
            "g",
            4,
            &specs,
            "herdr-turns",
        );
        assert_eq!(
            launch.args,
            vec![
                "turn-team",
                "start",
                "--leader=lead",
                "--member=a=impl:write",
                "--member=b=review:read",
                "--goal=g",
                "--steps=4",
                "--daemon",
            ]
        );
        assert!(launch
            .env
            .contains(&("HERDR_PANE_ID".into(), "w1:p1".into())));

        use ClientStartTurnsField::*;
        assert_eq!(next_team_field(Goal, 2), Turns);
        assert_eq!(next_team_field(Turns, 2), MemberPane(0));
        assert_eq!(next_team_field(MemberMode(0), 2), MemberPane(1));
        assert_eq!(next_team_field(MemberMode(1), 2), Goal);
        assert_eq!(next_team_field(Turns, 0), Goal);
        assert_eq!(
            cycle_team_pane(&candidates, &rows, 0, true).as_deref(),
            Some("a")
        );
        assert_eq!(
            cycle_team_pane(&candidates, &rows[..1], 0, true).as_deref(),
            Some("b")
        );
    }

    #[test]
    fn team_resume_validates_remaining_steps_and_passes_reply_by_path() {
        assert_eq!(validate_team_resume_steps(" 3 ", 17), Some(3));
        assert_eq!(validate_team_resume_steps("20", 0), Some(20));
        assert_eq!(validate_team_resume_steps("1", 19), Some(1));
        for (input, prior) in [("0", 0), ("-1", 1), ("x", 1), ("", 1), ("4", 17), ("1", 20)] {
            assert_eq!(validate_team_resume_steps(input, prior), None);
        }
        let workdir = Path::new("work dir");
        let run_dir = Path::new("work dir/team-notes/run");
        let reply = Path::new("temp dir/reply.txt");
        let launch = build_team_resume_launch("w1:p4", workdir, run_dir, 3, Some(reply));
        assert_eq!(
            launch.args,
            [
                "turn-team",
                "resume",
                "--run-dir",
                "work dir/team-notes/run",
                "--extra-steps",
                "3",
                "--owner-reply-file",
                "temp dir/reply.txt",
                "--daemon"
            ],
        );
        let launch = build_team_resume_launch("w1:p4", workdir, run_dir, 3, None);
        assert!(!launch.args.iter().any(|arg| arg == "--owner-reply-file"));
    }

    #[cfg(unix)]
    #[test]
    fn team_resume_launcher_reports_child_rejection() {
        let launch = StartTurnsLaunch {
            program: "/bin/sh".into(),
            args: vec![
                "-c".into(),
                "printf 'runner lock is held\n' >&2; exit 2".into(),
            ],
            env: Vec::new(),
            workdir: std::env::current_dir().unwrap(),
        };
        assert_eq!(
            run_team_resume_launcher(&launch).unwrap_err(),
            "runner lock is held"
        );
    }

    #[cfg(unix)]
    #[test]
    fn team_resume_reply_file_is_private_and_reused_after_launcher_failure() {
        use std::os::unix::fs::PermissionsExt;

        let run_dir =
            std::env::temp_dir().join(format!("herdr-test-team-reply-{}", std::process::id()));
        fs::create_dir(&run_dir).unwrap();
        let resume = ClientTeamResume {
            run_dir: run_dir.clone(),
            completed_steps: 1,
            outcome: "asking".into(),
        };
        let path = write_team_resume_reply(&resume, "確認済み").unwrap();
        assert_eq!(path.parent(), Some(run_dir.as_path()));
        assert_eq!(
            fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o600
        );
        assert_eq!(fs::read_to_string(&path).unwrap(), "確認済み");
        let launch = StartTurnsLaunch {
            program: run_dir.join("missing-launcher").display().to_string(),
            args: Vec::new(),
            env: Vec::new(),
            workdir: run_dir.clone(),
        };
        assert!(run_team_resume_launcher(&launch).is_err());
        assert!(path.exists());
        assert_eq!(
            prepare_team_resume_reply(&resume, "確認済み", Some(&path)).unwrap(),
            Some(path.clone())
        );
        fs::remove_file(path).unwrap();
        fs::remove_dir(run_dir).unwrap();
    }

    #[test]
    fn team_resume_delivers_notifications_after_closing_the_waiting_form() {
        use crate::input::TerminalKey;
        use crossterm::event::KeyModifiers;
        use std::time::Instant;

        for failure in [false, true] {
            let mut state =
                ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
            state.config.toast_delivery = crate::config::ToastDelivery::Herdr;
            let run_dir = PathBuf::from("/repo/team-notes/20261211-000001");
            state.open_team_resume_overlay(
                "w1:p4".into(),
                ClientTeamResume {
                    run_dir: run_dir.clone(),
                    completed_steps: 1,
                    outcome: "asking".into(),
                },
            );
            let (sender, receiver) = mpsc::channel();
            state.pending_team_resume = Some(PendingTeamResume {
                pane_id: "w1:p4".into(),
                run_dir: run_dir.clone(),
                reply: failure.then(|| run_dir.join("owner-reply-kept.txt")),
                receiver,
            });
            if let Some(ClientShellOverlay::StartTurns(start)) = state.overlay.as_mut() {
                start.starting = true;
            }
            state.route_start_turns_overlay_key(
                &TerminalKey::new(KeyCode::Esc, KeyModifiers::NONE),
                &mut ClientShellInput::default(),
            );
            assert!(state.overlay.is_none());
            assert!(state.pending_team_resume.is_some());
            sender
                .send(if failure {
                    Err("runner lock is held".into())
                } else {
                    Ok(())
                })
                .unwrap();
            let now = Instant::now();
            assert!(state.tick_endpoint_error(now));
            state.tick_notifications(now);
            let toast = state.visible_notification.as_ref().expect("resume toast");
            assert_eq!(
                toast.event.title,
                if failure {
                    "Could not resume team"
                } else {
                    "Team resumed"
                }
            );
            assert_eq!(state.retained_team_reply.is_some(), failure);
            assert!(state.pending_team_resume.is_none());
            assert!(state.overlay.is_none());
        }
    }

    #[test]
    fn build_turn_init_uses_subcommand_without_slash() {
        let launch = build_turn_init_launch("w1:p1", Path::new("/repo"), "herdr-turns");
        assert_eq!(launch.args, vec!["turn-init"]);
    }
}
