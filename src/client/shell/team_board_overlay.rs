use super::*;
use crate::client::shell::team_board::ClientTeamBoardOverlay;
use crate::i18n::{t, Msg};
use ratatui::widgets::{Paragraph, Widget, Wrap};

pub(super) fn render_team_board(
    b: &mut Buffer,
    board: &ClientTeamBoardOverlay,
    language: crate::config::UiLanguage,
    p: &Palette,
) -> Option<OverlayRender> {
    let tr = |message| t(language, message);
    let area = popup(b.area, 110, 29)?;
    let inner = panel(b, area, p.accent, p.panel_bg)?;
    let text = Style::default().fg(p.text).bg(p.panel_bg);
    let muted = text.fg(p.subtext0);
    let error = text.fg(p.red);
    let heading = text.fg(p.accent).add_modifier(Modifier::BOLD);
    let title = tr(Msg::CtxTeamBoard).trim_end_matches("...");
    put_text(b, inner.x, inner.y, inner.width, title, heading);
    if inner.height < 10 || inner.width < 42 {
        if inner.height > 1 {
            put_text(
                b,
                inner.x,
                inner.y + 1,
                inner.width,
                tr(Msg::TeamTooSmall),
                error,
            );
        }
        return Some(OverlayRender {
            area,
            ..OverlayRender::default()
        });
    }

    let model = board.model.as_ref();
    let name = board
        .run_dir
        .file_name()
        .unwrap_or_default()
        .to_string_lossy();
    if let Some(model) = model {
        let goal = crate::ui::truncate_end(
            &model.goal.replace(['\r', '\n'], " "),
            usize::from(inner.width),
        );
        put_text(b, inner.x, inner.y + 1, inner.width, &goal, text);
        let steps = model
            .steps
            .map_or_else(|| "—".into(), |value| value.to_string());
        put_text(
            b,
            inner.x,
            inner.y + 2,
            inner.width,
            &format!(
                "{name} · {} · {} {}/{steps}",
                model.outcome,
                tr(Msg::TeamBoardStep),
                model.step
            ),
            muted,
        );
        Paragraph::new(model.summary.as_str())
            .style(text)
            .wrap(Wrap { trim: true })
            .render(Rect::new(inner.x, inner.y + 3, inner.width, 2), b);
    } else {
        put_text(b, inner.x, inner.y + 1, inner.width, &name, muted);
    }

    let body = Rect::new(inner.x, inner.y + 6, inner.width, inner.height - 9);
    let page = usize::from(body.height);
    let mut footer = tr(Msg::TeamBoardNoReply).to_owned();
    let hint = if let Some(detail) = &board.detail {
        put_text(
            b,
            inner.x,
            inner.y + 5,
            inner.width,
            &detail.path.to_string_lossy(),
            heading,
        );
        let scroll = detail.scroll.min(detail.lines.len().saturating_sub(page));
        for (line, y) in detail.lines.iter().skip(scroll).zip(body.y..body.bottom()) {
            put_text(b, body.x, y, body.width, line, text);
        }
        footer = if detail.truncated {
            tr(Msg::TeamBoardReplyTruncated).into()
        } else {
            String::new()
        };
        tr(Msg::TeamBoardDetailHint)
    } else {
        let header = [
            tr(Msg::TeamBoardStep),
            tr(Msg::TeamBoardTask),
            tr(Msg::TeamBoardAssignee),
            tr(Msg::TeamBoardKind),
            tr(Msg::TeamBoardState),
            tr(Msg::TeamBoardAttempt),
            tr(Msg::TeamBoardVerdict),
        ];
        draw_columns(b, inner, inner.y + 5, header, heading);
        if let Some(model) = model {
            if model.rows.is_empty() {
                put_text(
                    b,
                    body.x,
                    body.y,
                    body.width,
                    tr(Msg::TeamBoardEmpty),
                    muted,
                );
            }
            let start = board.visible_start(page);
            for ((index, row), y) in model
                .rows
                .iter()
                .enumerate()
                .skip(start)
                .zip(body.y..body.bottom())
            {
                let style = if index == board.selected {
                    text.bg(p.surface0)
                } else {
                    text
                };
                let row_rect = Rect::new(body.x, y, body.width, 1);
                b.set_style(row_rect, style);
                draw_columns(
                    b,
                    row_rect,
                    y,
                    [
                        &row.step.to_string(),
                        &row.id,
                        &row.title,
                        row.kind.as_deref().unwrap_or("—"),
                        &row.state,
                        &row.attempt.to_string(),
                        row.verdict.as_deref().unwrap_or("—"),
                    ],
                    style,
                );
            }
        }
        if let Some(row) = board
            .selected_row()
            .filter(|row| !row.reply_path.as_os_str().is_empty())
        {
            footer = row.reply_path.to_string_lossy().into_owned();
        }
        tr(Msg::TeamBoardHint)
    };
    put_text(b, inner.x, inner.bottom() - 3, inner.width, &footer, muted);
    if let Some(message) = &board.error {
        put_text(b, inner.x, inner.bottom() - 2, inner.width, message, error);
    }
    put_text(b, inner.x, inner.bottom() - 1, inner.width, hint, muted);
    Some(OverlayRender {
        area,
        team_board_body: body,
        ..OverlayRender::default()
    })
}

fn draw_columns(b: &mut Buffer, area: Rect, y: u16, values: [&str; 7], style: Style) {
    const ENDS: [u32; 7] = [7, 29, 47, 60, 75, 87, 100];
    let mut left = area.x;
    for (end, value) in ENDS.into_iter().zip(values) {
        let right = area.x + (u32::from(area.width) * end / 100) as u16;
        put_text(
            b,
            left,
            y,
            right.saturating_sub(left).saturating_sub(1),
            value,
            style,
        );
        left = right;
    }
}
