use super::*;

pub(super) fn render_start_turns_overlay(
    b: &mut Buffer,
    start: &ClientStartTurnsOverlay,
    language: crate::config::UiLanguage,
    p: &Palette,
) -> Option<OverlayRender> {
    let title_msg = match start.mode {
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
            (" reports (1-7, same AI as this pane)", " reports", 12)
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
