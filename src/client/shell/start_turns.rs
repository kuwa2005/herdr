use super::*;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub(super) const START_TURNS_DEFAULT: u32 = 5;
pub(super) const START_TURNS_MIN: u32 = 1;
pub(super) const START_TURNS_MAX: u32 = 10;
pub(super) const SPAWN_REPORTS_DEFAULT: u32 = 3;
pub(super) const SPAWN_REPORTS_MIN: u32 = 1;
pub(super) const SPAWN_REPORTS_MAX: u32 = 7;
pub(super) const DIALOG_ROUNDS_DEFAULT: u32 = 3;
pub(super) const DIALOG_ROUNDS_MIN: u32 = 1;
pub(super) const DIALOG_ROUNDS_MAX: u32 = 20;
/// Display-metadata token that ``herdr-turns turn-dialog`` sets on both
/// participants while a dialog runs.
pub(super) const DIALOG_METADATA_TOKEN: &str = "herdr_dialog";
/// Display-metadata token that ``herdr-turns turn-team`` sets on every
/// member while a team runs.
pub(super) const TEAM_METADATA_TOKEN: &str = "herdr_team";
pub(super) const TEAM_STEPS_DEFAULT: u32 = 6;
pub(super) const TEAM_STEPS_MIN: u32 = 1;
pub(super) const TEAM_STEPS_MAX: u32 = 20;
/// Members besides the leader (the runner allows 4 panes in total).
pub(super) const TEAM_MEMBERS_MAX: usize = 3;
/// Role presets for team members: ``(role key, writes files)``.
pub(super) const TEAM_ROLE_PRESETS: [(&str, bool); 4] = [
    ("impl", true),
    ("review", false),
    ("test", false),
    ("research", false),
];
/// Role index meaning "type your own role key".
pub(super) const TEAM_ROLE_CUSTOM: usize = TEAM_ROLE_PRESETS.len();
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
    let message = || format!("reports must be {SPAWN_REPORTS_MIN}-{SPAWN_REPORTS_MAX}");
    let parsed: u32 = reports.trim().parse().map_err(|_| message())?;
    if !(SPAWN_REPORTS_MIN..=SPAWN_REPORTS_MAX).contains(&parsed) {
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
        0 => Msg::TeamRoleImpl,
        1 => Msg::TeamRoleReview,
        2 => Msg::TeamRoleTest,
        3 => Msg::TeamRoleResearch,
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
    if rows.len() > TEAM_MEMBERS_MAX {
        return Err(format!("at most {TEAM_MEMBERS_MAX} members"));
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
        if roles.contains(&role) {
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

fn spawn_start_turns_launch(launch: &StartTurnsLaunch) -> Result<(), String> {
    let mut command = Command::new(&launch.program);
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
    let mut child = command
        .spawn()
        .map_err(|err| format!("failed to start {}: {err}", launch.program))?;
    // Reap the launcher when it exits so it does not linger as a zombie for
    // the client's lifetime (turn-spawn / turn-stop exit quickly).
    std::thread::spawn(move || {
        let _ = child.wait();
    });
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
        }));
    }

    /// Add a member row with the first free agent pane (no-op at the limit).
    pub(super) fn add_team_member(&mut self) {
        let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() else {
            return;
        };
        if start.starting || start.mode != ClientStartTurnsMode::Team {
            return;
        }
        if start.team.len() >= TEAM_MEMBERS_MAX {
            start.error = Some(format!("at most {TEAM_MEMBERS_MAX} members"));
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
            KeyCode::Esc if !starting => {
                self.overlay = None;
                outcome.repaint = true;
            }
            KeyCode::Tab if !starting => {
                if let Some(ClientShellOverlay::StartTurns(start)) = self.overlay.as_mut() {
                    start.focused = if start.mode == ClientStartTurnsMode::Team {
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
                ClientStartTurnsField::Goal | ClientStartTurnsField::Turns => true,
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
            ClientStartTurnsMode::Dialog | ClientStartTurnsMode::Team => return,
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
        assert!(validate_spawn_reports("0").is_err());
        assert!(validate_spawn_reports("8").is_err());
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
        assert_eq!(keys, vec!["impl", "review", "test", "research"]);
        let ja: Vec<_> = (0..=TEAM_ROLE_CUSTOM)
            .map(|role| team_role_label(UiLanguage::Ja, role))
            .collect();
        assert_eq!(ja, vec!["実装", "レビュー", "検証", "調査", "自由入力"]);
        assert_eq!(team_role_label(UiLanguage::En, 0), "impl");
    }

    #[test]
    fn team_form_validation_launch_and_tab_order() {
        let candidates = vec!["a".to_string(), "b".to_string()];
        let mut rows = vec![new_team_row("a".into()), new_team_row("b".into())];
        set_team_role(&mut rows[1], 1);
        let (goal, steps, specs) = validate_team_form(" g ", "4", &rows, &candidates).unwrap();
        assert_eq!((goal.as_str(), steps), ("g", 4));
        assert_eq!(specs, vec!["a=impl:write", "b=review:read"]);
        assert!(validate_team_form("g", "21", &rows, &candidates).is_err());
        assert!(validate_team_form("g", "4", &[], &candidates).is_err());
        let mut dup = rows.clone();
        dup[1].role = 0;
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
    fn build_turn_init_uses_subcommand_without_slash() {
        let launch = build_turn_init_launch("w1:p1", Path::new("/repo"), "herdr-turns");
        assert_eq!(launch.args, vec!["turn-init"]);
    }
}
