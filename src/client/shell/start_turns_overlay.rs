use super::*;
use ratatui::widgets::{Paragraph, Widget, Wrap};

pub(super) fn render_start_turns_overlay(
    b: &mut Buffer,
    start: &ClientStartTurnsOverlay,
    language: crate::config::UiLanguage,
    p: &Palette,
) -> Option<OverlayRender> {
    if matches!(
        start.mode,
        ClientStartTurnsMode::Team | ClientStartTurnsMode::TeamResume
    ) {
        return render_team_start_overlay(b, start, language, p);
    }
    let title_msg = match start.mode {
        ClientStartTurnsMode::Team | ClientStartTurnsMode::TeamResume => return None,
        ClientStartTurnsMode::FromHere => crate::i18n::Msg::CtxStartTurns,
        ClientStartTurnsMode::LeaderHub => crate::i18n::Msg::CtxHubTurnRun,
        ClientStartTurnsMode::Spawn => crate::i18n::Msg::CtxTurnSpawn,
        ClientStartTurnsMode::Dialog => crate::i18n::Msg::CtxPaneDialog,
    };
    let dialog = start.mode == ClientStartTurnsMode::Dialog;
    let has_third = matches!(
        start.mode,
        ClientStartTurnsMode::Spawn | ClientStartTurnsMode::Dialog
    );
    let title = crate::i18n::t(language, title_msg)
        .trim_end_matches("...")
        .trim_end_matches('…');
    let popup = popup(b.area, 72, 14)?;
    let inner = panel(b, popup, p.accent, p.panel_bg)?;
    put_text(
        b,
        inner.x,
        inner.y,
        inner.width,
        &format!(" {title}"),
        Style::default()
            .fg(p.text)
            .bg(p.panel_bg)
            .add_modifier(Modifier::BOLD),
    );
    put_text(
        b,
        inner.x,
        inner.y + 2,
        inner.width,
        if dialog {
            " topic (first message to start the conversation)"
        } else {
            " goal"
        },
        Style::default().fg(p.overlay0).bg(p.panel_bg),
    );
    let goal = Rect::new(inner.x, inner.y + 3, inner.width, 1);
    let goal_bg = if start.focused == ClientStartTurnsField::Goal {
        p.surface0
    } else {
        p.panel_bg
    };
    b.set_style(goal, Style::default().fg(p.text).bg(goal_bg));
    let goal_cursor = text_editor::render(
        b,
        Rect::new(goal.x + 1, goal.y, goal.width.saturating_sub(1), 1),
        &start.goal,
        Style::default().fg(p.text).bg(goal_bg),
    );
    put_text(
        b,
        inner.x,
        inner.y + 5,
        inner.width,
        if dialog {
            " rounds (1-20)"
        } else {
            " turns (1-10)"
        },
        Style::default().fg(p.overlay0).bg(p.panel_bg),
    );
    let turns = Rect::new(inner.x, inner.y + 6, inner.width.min(12), 1);
    let turns_bg = if start.focused == ClientStartTurnsField::Turns {
        p.surface0
    } else {
        p.panel_bg
    };
    b.set_style(turns, Style::default().fg(p.text).bg(turns_bg));
    let turns_cursor = text_editor::render(
        b,
        Rect::new(turns.x + 1, turns.y, turns.width.saturating_sub(1), 1),
        &start.turns,
        Style::default().fg(p.text).bg(turns_bg),
    );
    // Third field next to turns: report count (Spawn, same AI kind as this
    // pane) or the partner's pane name (Dialog). Narrow overlays put it on its
    // own row below turns, so the field is always visible whenever it can
    // take focus.
    let (reports, reports_cursor) = if has_third {
        let wide = inner.width > 34;
        let (wide_label, narrow_label, field_cap) = if dialog {
            (" to (pane name)", " to", 32)
        } else {
            (" reports (1+, same AI as this pane)", " reports", 12)
        };
        let (label_x, label_y, label, field_x, field_y) = if wide {
            let x = inner.x.saturating_add(20);
            (x, inner.y + 5, wide_label, x, inner.y + 6)
        } else {
            (
                inner.x,
                inner.y + 7,
                narrow_label,
                inner.x.saturating_add(9),
                inner.y + 7,
            )
        };
        put_text(
            b,
            label_x,
            label_y,
            inner.width.saturating_sub(label_x.saturating_sub(inner.x)),
            label,
            Style::default().fg(p.overlay0).bg(p.panel_bg),
        );
        let field_width =
            field_cap.min(inner.width.saturating_sub(field_x.saturating_sub(inner.x)));
        let reports = Rect::new(field_x, field_y, field_width, 1);
        let reports_bg = if start.focused == ClientStartTurnsField::Reports {
            p.surface0
        } else {
            p.panel_bg
        };
        b.set_style(reports, Style::default().fg(p.text).bg(reports_bg));
        let cursor = text_editor::render(
            b,
            Rect::new(reports.x + 1, reports.y, reports.width.saturating_sub(1), 1),
            &start.reports,
            Style::default().fg(p.text).bg(reports_bg),
        );
        (reports, cursor)
    } else {
        (Rect::default(), None)
    };
    put_text(
        b,
        inner.x,
        inner.y + 8,
        inner.width,
        &format!(" cwd {}", start.workdir),
        Style::default().fg(p.subtext0).bg(p.panel_bg),
    );
    if start.starting {
        put_text(
            b,
            inner.x,
            inner.y + 9,
            inner.width,
            " starting…",
            Style::default().fg(p.accent).bg(p.panel_bg),
        );
    } else if let Some(error) = start.error.as_deref() {
        put_text(
            b,
            inner.x,
            inner.y + 9,
            inner.width,
            &format!(" {error}"),
            Style::default().fg(p.red).bg(p.panel_bg),
        );
    } else {
        put_text(
            b,
            inner.x,
            inner.y + 9,
            inner.width,
            " tab field  ↵ start  esc cancel",
            Style::default().fg(p.overlay0).bg(p.panel_bg),
        );
    }
    let buttons = row(inner, &[16, 12], 2, 11);
    let [primary, cancel] = buttons.as_slice() else {
        return None;
    };
    button(
        b,
        *primary,
        " ↵ start ",
        Style::default()
            .fg(contrast(p))
            .bg(p.accent)
            .add_modifier(Modifier::BOLD),
    );
    button(
        b,
        *cancel,
        " esc cancel ",
        Style::default()
            .fg(p.text)
            .bg(p.surface0)
            .add_modifier(Modifier::BOLD),
    );
    let cursor = if start.starting {
        None
    } else {
        match start.focused {
            ClientStartTurnsField::Goal => goal_cursor,
            ClientStartTurnsField::Turns => turns_cursor,
            ClientStartTurnsField::Reports => reports_cursor,
            _ => None,
        }
    };
    Some(OverlayRender {
        area: popup,
        primary: *primary,
        clear: Rect::default(),
        cancel: *cancel,
        start_turns_goal: goal,
        start_turns_turns: turns,
        start_turns_reports: reports,
        cursor,
        ..OverlayRender::default()
    })
}

fn field_style(p: &Palette, focused: bool) -> Style {
    Style::default()
        .fg(p.text)
        .bg(if focused { p.surface0 } else { p.panel_bg })
}

fn team_editor(
    b: &mut Buffer,
    area: Rect,
    editor: &TextEditor,
    p: &Palette,
    focused: bool,
) -> Option<crate::protocol::CursorState> {
    let style = field_style(p, focused);
    b.set_style(area, style);
    text_editor::render(
        b,
        Rect::new(area.x + 1, area.y, area.width.saturating_sub(1), 1),
        editor,
        style,
    )
}

fn team_buttons(
    b: &mut Buffer,
    inner: Rect,
    offset: u16,
    primary_label: &str,
    cancel_label: &str,
    p: &Palette,
) -> Option<(Rect, Rect)> {
    let buttons = row(inner, &[16, 12], 2, offset);
    let [primary, cancel] = buttons.as_slice() else {
        return None;
    };
    button(
        b,
        *primary,
        primary_label,
        Style::default()
            .fg(contrast(p))
            .bg(p.accent)
            .add_modifier(Modifier::BOLD),
    );
    button(
        b,
        *cancel,
        cancel_label,
        Style::default()
            .fg(p.text)
            .bg(p.surface0)
            .add_modifier(Modifier::BOLD),
    );
    Some((*primary, *cancel))
}

/// First visible member index so *focused* stays on screen.
fn team_member_scroll(count: usize, visible: usize, focused: Option<usize>) -> usize {
    if count <= visible || visible == 0 {
        return 0;
    }
    let max_scroll = count - visible;
    match focused {
        Some(i) if i >= visible => (i + 1 - visible).min(max_scroll),
        Some(i) if i >= max_scroll => max_scroll.min(i),
        _ => 0,
    }
}

/// ``◀ value ▶`` picker; returns the hit rects (prev, body, next).
fn picker(
    b: &mut Buffer,
    x: u16,
    y: u16,
    width: u16,
    value: &str,
    style: Style,
) -> (Rect, Rect, Rect) {
    let area = Rect::new(x, y, width, 1);
    b.set_style(area, style);
    put_text(b, x, y, 1, "◀", style);
    put_text(b, x + 2, y, width.saturating_sub(4), value, style);
    put_text(b, x + width.saturating_sub(1), y, 1, "▶", style);
    (
        Rect::new(x, y, 1, 1),
        Rect::new(x + 1, y, width.saturating_sub(2), 1),
        Rect::new(x + width.saturating_sub(1), y, 1, 1),
    )
}

/// The team form: goal, steps, then one row per member
/// ``◀ pane ▶  ◀ role ▶  [write]  [−]`` and ``[+ add]``.
fn render_team_start_overlay(
    b: &mut Buffer,
    start: &ClientStartTurnsOverlay,
    language: crate::config::UiLanguage,
    p: &Palette,
) -> Option<OverlayRender> {
    use super::start_turns::{team_role_label, TEAM_ROLE_CUSTOM};
    use crate::i18n::Msg;
    let tr = |msg: Msg| crate::i18n::t(language, msg);
    let resume = start.team_resume.as_ref();
    let title = tr(if resume.is_some() {
        Msg::CtxTeamResume
    } else {
        Msg::CtxTeamStart
    })
    .trim_end_matches("...")
    .trim_end_matches('…');
    // Start form: 3 member rows fit in height 17; extra members grow it
    // until the terminal clips the popup, then the member list scrolls.
    let extra_member_rows = if resume.is_some() {
        0
    } else {
        (start.team.len().max(1) as u16).saturating_sub(3)
    };
    let (width, base_height, min_width): (u16, u16, u16) = match resume {
        Some(resume) => (64, if resume.is_asking() { 12 } else { 10 }, 30),
        None => (72, 17 + extra_member_rows, 63),
    };
    let error_lines = if resume.is_some() && start.error.is_some() {
        1 + b.area.height.saturating_sub(base_height + 2).min(2)
    } else {
        1
    };
    let wanted_height = base_height + error_lines - 1;
    let height = if resume.is_some() {
        wanted_height
    } else {
        wanted_height.min(b.area.height.saturating_sub(2)).max(4)
    };
    let popup = popup(b.area, width, height)?;
    let inner = panel(b, popup, p.accent, p.panel_bg)?;
    let label = Style::default().fg(p.overlay0).bg(p.panel_bg);
    let too_small = if resume.is_some() {
        inner.width < min_width || inner.height < wanted_height.saturating_sub(2)
    } else {
        // heading through headers (7) + one member + cwd/hint/buttons (3)
        inner.width < min_width || inner.height < 12
    };
    if too_small {
        let message = if resume.is_some() {
            format!(" {}", tr(Msg::TeamTooSmall))
        } else {
            format!(" {} · {}", start.team.len(), tr(Msg::TeamFormTooSmall))
        };
        put_text(
            b,
            inner.x,
            inner.y,
            inner.width,
            &message,
            Style::default().fg(p.red).bg(p.panel_bg),
        );
        return Some(OverlayRender {
            area: popup,
            ..OverlayRender::default()
        });
    }
    let heading = if resume.is_some() {
        format!(" {title}")
    } else {
        format!(" {title}  ({}: {})", tr(Msg::TeamLeader), start.team_leader)
    };
    put_text(
        b,
        inner.x,
        inner.y,
        inner.width,
        &heading,
        Style::default()
            .fg(p.text)
            .bg(p.panel_bg)
            .add_modifier(Modifier::BOLD),
    );
    if let Some(resume) = resume {
        let available = super::start_turns::TEAM_STEPS_MAX - resume.completed_steps;
        let run_name = resume
            .run_dir
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or_default();
        put_text(
            b,
            inner.x,
            inner.y + 1,
            inner.width,
            &format!(
                " {run_name} · {} · {} {}",
                resume.outcome,
                tr(Msg::TeamCompletedSteps),
                resume.completed_steps
            ),
            label,
        );
        put_text(
            b,
            inner.x,
            inner.y + 2,
            inner.width,
            &format!(" {} (1–{available})", tr(Msg::TeamExtraSteps)),
            label,
        );
        let turns = Rect::new(inner.x, inner.y + 3, 6, 1);
        let steps_focused = start.focused == ClientStartTurnsField::Turns;
        let steps_cursor = team_editor(b, turns, &start.turns, p, steps_focused);
        let (reply, reply_cursor) = if resume.is_asking() {
            put_text(
                b,
                inner.x,
                inner.y + 5,
                inner.width,
                &format!(" {}", tr(Msg::TeamOwnerReply)),
                label,
            );
            let rect = Rect::new(inner.x, inner.y + 6, inner.width, 1);
            (rect, team_editor(b, rect, &start.goal, p, !steps_focused))
        } else {
            (Rect::default(), None)
        };
        let footer = inner.height - 1;
        if start.starting {
            put_text(
                b,
                inner.x,
                inner.y + footer - 1,
                inner.width,
                tr(Msg::TeamStarting),
                Style::default().fg(p.accent).bg(p.panel_bg),
            );
        } else if let Some(error) = start.error.as_deref() {
            Paragraph::new(error)
                .style(Style::default().fg(p.red).bg(p.panel_bg))
                .wrap(Wrap { trim: true })
                .render(
                    Rect::new(
                        inner.x,
                        inner.y + footer - error_lines,
                        inner.width,
                        error_lines,
                    ),
                    b,
                );
        }
        let (primary, cancel) = team_buttons(
            b,
            inner,
            footer,
            tr(Msg::TeamResumeButton),
            tr(Msg::TeamCancelButton),
            p,
        )?;
        return Some(OverlayRender {
            area: popup,
            primary,
            cancel,
            start_turns_goal: reply,
            start_turns_turns: turns,
            cursor: if start.starting {
                None
            } else if steps_focused {
                steps_cursor
            } else {
                reply_cursor
            },
            ..OverlayRender::default()
        });
    }
    put_text(
        b,
        inner.x,
        inner.y + 2,
        inner.width,
        &format!(" {}", tr(Msg::TeamGoal)),
        label,
    );
    let goal = Rect::new(inner.x, inner.y + 3, inner.width, 1);
    let goal_cursor = team_editor(
        b,
        goal,
        &start.goal,
        p,
        start.focused == ClientStartTurnsField::Goal,
    );
    put_text(
        b,
        inner.x,
        inner.y + 4,
        18,
        &format!(" {}", tr(Msg::TeamSteps)),
        label,
    );
    let turns = Rect::new(
        inner.x.saturating_add(18),
        inner.y + 4,
        6.min(inner.width),
        1,
    );
    let turns_cursor = team_editor(
        b,
        turns,
        &start.turns,
        p,
        start.focused == ClientStartTurnsField::Turns,
    );
    // Column headers sit at the same x as the fields below them, so
    // full-width labels cannot push them out of line.
    for (x, width, msg) in [
        (0, 16, Msg::TeamMembers),
        (16, 18, Msg::TeamColPane),
        (34, 16, Msg::TeamColRole),
        (50, 9, Msg::TeamColMode),
    ] {
        put_text(
            b,
            inner.x + x,
            inner.y + 6,
            width,
            &format!(" {}", tr(msg)),
            label,
        );
    }
    let mut hits = Vec::new();
    let mut role_cursor = None;
    let show_add = !start.team.is_empty() && start.team.len() < start.team_candidates.len();
    let button_off = inner.height.saturating_sub(1);
    let (cwd_off, hint_off) = if inner.height >= 15 {
        (inner.height - 4, inner.height - 3)
    } else {
        (
            inner.height.saturating_sub(3),
            inner.height.saturating_sub(2),
        )
    };
    let member_slots = if show_add {
        cwd_off.saturating_sub(8)
    } else {
        cwd_off.saturating_sub(7)
    }
    .max(1);
    let visible = usize::from(member_slots);
    let focused_member = match start.focused {
        ClientStartTurnsField::MemberPane(i)
        | ClientStartTurnsField::MemberRole(i)
        | ClientStartTurnsField::MemberMode(i) => Some(i),
        _ => None,
    };
    let scroll = team_member_scroll(start.team.len(), visible, focused_member);
    let shown = start.team.len().saturating_sub(scroll).min(visible);
    if start.team.len() > visible {
        let first = scroll + 1;
        let last = scroll + shown;
        put_text(
            b,
            inner.x + inner.width.saturating_sub(12),
            inner.y + 6,
            12,
            &format!("{first}-{last}/{}", start.team.len()),
            label,
        );
    }
    for (i, row) in start.team.iter().enumerate().skip(scroll).take(shown) {
        let y = inner.y + 7 + (i - scroll) as u16;
        put_text(b, inner.x, y, 4, &format!("  {}", i + 1), label);
        let pane_focus = start.focused == ClientStartTurnsField::MemberPane(i);
        let (prev, body, next) = picker(
            b,
            inner.x + 16,
            y,
            16,
            &row.pane,
            field_style(p, pane_focus),
        );
        hits.push((prev, ClientTeamHit::PanePrev(i)));
        hits.push((body, ClientTeamHit::Pane(i)));
        hits.push((next, ClientTeamHit::PaneNext(i)));
        let role_focus = start.focused == ClientStartTurnsField::MemberRole(i);
        let role_style = field_style(p, role_focus);
        let role_x = inner.x + 34;
        if row.role == TEAM_ROLE_CUSTOM {
            let (prev, body, next) = picker(b, role_x, y, 14, "", role_style);
            let cursor = text_editor::render(
                b,
                Rect::new(body.x + 1, y, body.width.saturating_sub(2), 1),
                &row.custom_role,
                role_style,
            );
            if row.custom_role.as_str().is_empty() && !role_focus {
                put_text(
                    b,
                    body.x + 1,
                    y,
                    body.width.saturating_sub(2),
                    tr(Msg::TeamRoleCustom),
                    label.bg(role_style.bg.unwrap_or(p.panel_bg)),
                );
            }
            if role_focus {
                role_cursor = cursor;
            }
            hits.push((prev, ClientTeamHit::RolePrev(i)));
            hits.push((body, ClientTeamHit::Role(i)));
            hits.push((next, ClientTeamHit::RoleNext(i)));
        } else {
            let name = team_role_label(language, row.role);
            let (prev, body, next) = picker(b, role_x, y, 14, name, role_style);
            hits.push((prev, ClientTeamHit::RolePrev(i)));
            hits.push((body, ClientTeamHit::Role(i)));
            hits.push((next, ClientTeamHit::RoleNext(i)));
        }
        let mode_focus = start.focused == ClientStartTurnsField::MemberMode(i);
        let mode = Rect::new(inner.x + 50, y, 7, 1);
        let mode_style = if row.write {
            field_style(p, mode_focus).fg(p.accent)
        } else {
            field_style(p, mode_focus)
        };
        button(
            b,
            mode,
            tr(if row.write {
                Msg::TeamModeWrite
            } else {
                Msg::TeamModeRead
            }),
            mode_style,
        );
        hits.push((mode, ClientTeamHit::Mode(i)));
        if start.team.len() > 1 {
            let remove = Rect::new(inner.x + 59, y, 3, 1);
            button(
                b,
                remove,
                tr(Msg::TeamRemove),
                Style::default().fg(p.red).bg(p.panel_bg),
            );
            hits.push((remove, ClientTeamHit::Remove(i)));
        }
    }
    if start.team.is_empty() {
        put_text(
            b,
            inner.x,
            inner.y + 7,
            inner.width,
            &format!("  {}", tr(Msg::TeamNoAgents)),
            Style::default().fg(p.red).bg(p.panel_bg),
        );
    } else if show_add {
        let add = Rect::new(inner.x + 16, inner.y + 7 + shown as u16, 9, 1);
        button(
            b,
            add,
            tr(Msg::TeamAdd),
            Style::default().fg(p.accent).bg(p.panel_bg),
        );
        hits.push((add, ClientTeamHit::Add));
    }
    put_text(
        b,
        inner.x,
        inner.y + cwd_off,
        inner.width,
        &format!(" cwd {}", start.workdir),
        Style::default().fg(p.subtext0).bg(p.panel_bg),
    );
    let (message, style) = if start.starting {
        (
            format!(" {}", tr(Msg::TeamStarting)),
            Style::default().fg(p.accent).bg(p.panel_bg),
        )
    } else if let Some(error) = start.error.as_deref() {
        (
            format!(" {error}"),
            Style::default().fg(p.red).bg(p.panel_bg),
        )
    } else {
        (format!(" {}", tr(Msg::TeamHint)), label)
    };
    put_text(b, inner.x, inner.y + hint_off, inner.width, &message, style);
    let (primary, cancel) = team_buttons(
        b,
        inner,
        button_off,
        tr(Msg::TeamStartButton),
        tr(Msg::TeamCancelButton),
        p,
    )?;
    let cursor = if start.starting {
        None
    } else {
        match start.focused {
            ClientStartTurnsField::Goal => goal_cursor,
            ClientStartTurnsField::Turns => turns_cursor,
            ClientStartTurnsField::MemberRole(_) => role_cursor,
            _ => None,
        }
    };
    Some(OverlayRender {
        area: popup,
        primary,
        clear: Rect::default(),
        cancel,
        start_turns_goal: goal,
        start_turns_turns: turns,
        team_hits: hits,
        cursor,
        ..OverlayRender::default()
    })
}
