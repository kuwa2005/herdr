use super::*;

#[test]
fn tab_overflow_controls_scroll_the_client_owned_tab_bar() {
    let mut snapshot = snapshot();
    snapshot.tabs.extend((2..=8).map(|number| ClientShellTab {
        tab_id: format!("tab_{number}"),
        workspace_id: "ws_1".into(),
        number,
        label: number.to_string(),
        custom_label: false,
        zoomed: false,
        focused: false,
        agent_status: AgentStatus::Idle,
    }));
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snapshot));
    state.set_pane_surface(surface());
    state.compose(80, 20).expect("overflow tab bar");

    assert!(state.hits.tab_scroll_right.width > 0);
    let scroll_right = state.hits.tab_scroll_right;
    let outcome =
        state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
            kind: MouseEventKind::Down(MouseButton::Left),
            column: scroll_right.x + 1,
            row: scroll_right.y,
            modifiers: KeyModifiers::empty(),
        })]);
    assert!(outcome.repaint);
    assert_eq!(state.tab_scroll, 1);

    let mut update = state.snapshot.as_deref().expect("snapshot").clone();
    update.focused_tab_id = Some("tab_8".into());
    for tab in &mut update.tabs {
        tab.focused = tab.tab_id == "tab_8";
    }
    state.set_snapshot(Box::new(update));
    state.compose(80, 20).expect("focused overflow tab");
    assert!(state.hits.tabs.iter().any(|(_, tab_id)| tab_id == "tab_8"));

    state.compose(300, 20).expect("tabs without overflow");
    assert_eq!(state.tab_scroll, 0);
    assert_eq!(state.hits.tabs.len(), 8);
    state.compose(80, 20).expect("focused tab after narrowing");
    assert!(state.hits.tabs.iter().any(|(_, tab_id)| tab_id == "tab_8"));
}

#[test]
fn focused_last_overflow_tab_shows_its_full_label() {
    let mut projected = snapshot();
    let labels = [
        "1",
        "Laiza Portfolio Site",
        "linkedin posts",
        "update cv",
        "nvim",
        "brother",
        "day organiser",
        "nvim test",
    ];
    projected.tabs = labels
        .iter()
        .enumerate()
        .map(|(index, label)| ClientShellTab {
            tab_id: format!("tab_{}", index + 1),
            workspace_id: "ws_1".into(),
            number: index + 1,
            label: (*label).into(),
            custom_label: index > 0,
            zoomed: false,
            focused: index == 7,
            agent_status: AgentStatus::Idle,
        })
        .collect();
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    for number in [8, 7, 8] {
        let tab_id = format!("tab_{number}");
        projected.focused_tab_id = Some(tab_id.clone());
        projected.workspaces[0].active_tab_id = tab_id.clone();
        projected.panes[0].tab_id = tab_id.clone();
        for tab in &mut projected.tabs {
            tab.focused = tab.tab_id == tab_id;
        }
        state.set_snapshot(Box::new(projected.clone()));
        state.set_pane_surface(surface());
        let frame = state
            .compose(133, 20)
            .expect("reporter's overflowing strip");
        assert_eq!(
            state.hits.new_tab.right() - state.hits.tab_scroll_left.x,
            107
        );
        let rect = state
            .hits
            .tabs
            .iter()
            .find(|(_, id)| id == &tab_id)
            .expect("focused tab")
            .0;
        let text = (rect.x..rect.right())
            .map(|x| {
                frame.cells[(rect.y * frame.width + x) as usize]
                    .symbol
                    .as_str()
            })
            .collect::<String>();
        assert!(
            text.contains(labels[number - 1]),
            "focused tab rendered as {text:?}, rect={rect:?}"
        );
    }

    // Manual scrolling must be able to reveal the rest of a partially drawn last tab.
    let end_scroll = state.tab_scroll;
    let left = state.hits.tab_scroll_left;
    state.handle_raw_events(vec![RawInputEvent::Mouse(MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Left),
        column: left.x + 1,
        row: left.y,
        modifiers: KeyModifiers::empty(),
    })]);
    let frame = state.compose(133, 20).expect("manual scroll left");
    assert_eq!(state.tab_scroll, end_scroll - 1);
    let right = state.hits.tab_scroll_right;
    assert_eq!(
        frame.cells[(right.y * frame.width + right.x + 1) as usize].fg,
        crate::protocol::color_to_u32(state.config.palette.overlay1),
        "right arrow stays enabled while the final tab is clipped"
    );
    state.handle_raw_events(vec![RawInputEvent::Mouse(MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Left),
        column: right.x + 1,
        row: right.y,
        modifiers: KeyModifiers::empty(),
    })]);
    let frame = state.compose(133, 20).expect("manual scroll right");
    assert_eq!(state.tab_scroll, end_scroll);
    assert!(frame_rows(&frame)[0].contains("nvim test"));
    assert_eq!(
        frame.cells[(right.y * frame.width + right.x + 1) as usize].fg,
        crate::protocol::color_to_u32(state.config.palette.overlay0),
        "right arrow dims at the useful scroll limit"
    );
}

#[test]
fn focused_workspace_change_reveals_new_workspace_in_full_sidebar() {
    let mut initial = snapshot();
    let template = initial.workspaces[0].clone();
    initial.workspaces = (1..=12)
        .map(|number| ClientShellWorkspace {
            workspace_id: format!("ws_{number}"),
            number,
            label: format!("space-{number}"),
            branch: None,
            focused: number == 1,
            ..template.clone()
        })
        .collect();

    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(initial));
    state.set_pane_surface(surface());
    state.compose(106, 20).expect("full sidebar");
    assert!(state.hits.workspace_max_scroll > 0);
    assert!(state
        .hits
        .workspaces
        .iter()
        .all(|hit| hit.workspace_id != "ws_12"));

    let mut update = state.snapshot.as_deref().expect("snapshot").clone();
    update.revision = 2;
    update.focused_workspace_id = Some("ws_12".into());
    for workspace in &mut update.workspaces {
        workspace.focused = workspace.workspace_id == "ws_12";
    }
    let mut updated_surface = surface();
    updated_surface.projection_revision = 2;
    state.set_snapshot(Box::new(update));
    state.set_pane_surface(updated_surface);
    state.compose(106, 2).expect("zero-height workspace body");
    assert!(state.reveal_focused_workspace);
    state.compose(106, 20).expect("updated full sidebar");

    assert!(state
        .hits
        .workspaces
        .iter()
        .any(|hit| hit.workspace_id == "ws_12"));
}

#[test]
fn client_owned_sidebar_dividers_resize_live() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snapshot()));
    state.set_pane_surface(surface());
    state.compose(106, 30).expect("expanded sidebar");
    assert!(state.hits.machines.is_empty());
    let workspace_body = state.hits.workspace_body;
    let needless_scroll =
        state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
            kind: MouseEventKind::ScrollDown,
            column: workspace_body.x,
            row: workspace_body.y,
            modifiers: KeyModifiers::empty(),
        })]);
    assert_eq!(state.hits.workspace_max_scroll, 0);
    assert_eq!(state.workspace_scroll, 0);
    assert!(!needless_scroll.repaint);
    let width_divider = state.hits.sidebar_divider;
    state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Left),
        column: width_divider.x,
        row: width_divider.y + 2,
        modifiers: KeyModifiers::empty(),
    })]);
    let resize =
        state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
            kind: MouseEventKind::Drag(MouseButton::Left),
            column: 31,
            row: width_divider.y + 2,
            modifiers: KeyModifiers::empty(),
        })]);
    assert_eq!(state.sidebar_width, 32);
    assert!(state.sidebar_width_manual);
    assert!(resize.repaint);
    assert!(resize.resize);
    let waiting_frame = state.compose(106, 30).expect("waiting for resized surface");
    let waiting_text: String = waiting_frame
        .cells
        .iter()
        .map(|cell| cell.symbol.as_str())
        .collect();
    assert!(
        waiting_text.contains(" spaces"),
        "local sidebar must keep spaces while resizing: {waiting_text}"
    );
    let divider_x = state.hits.sidebar_divider.x as usize;
    assert_eq!(
        waiting_frame.cells[divider_x].symbol.as_str(),
        "|",
        "sidebar/pane separator must stay ASCII-narrow for CJK Ambiguous-wide hosts"
    );
    assert!(!waiting_text.contains(" machines"));
    assert!(!waiting_text.contains("Select a connected machine"));
    assert!(!waiting_text.contains("LIVE"));
    assert!(waiting_frame.cursor.is_none());
    assert!(state.pane_surface.is_none());
    assert!(state.hits.panes.is_empty());
    assert!(state.hits.pane_splits.is_empty());
    assert!(state.hits.machines.is_empty());
    assert_eq!(state.hits.sidebar_divider.x, 31);
    assert_eq!(state.hits.workspaces[0].workspace_id, "ws_1");

    let next_resize =
        state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
            kind: MouseEventKind::Drag(MouseButton::Left),
            column: 32,
            row: width_divider.y + 2,
            modifiers: KeyModifiers::empty(),
        })]);
    assert!(next_resize.resize);
    state.compose(106, 30).expect("continued resize");
    assert_eq!(state.hits.sidebar_divider.x, 32);
    state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Up(MouseButton::Left),
        column: 32,
        row: width_divider.y + 2,
        modifiers: KeyModifiers::empty(),
    })]);
    assert!(state.chrome_drag.is_none());

    state.set_pane_surface(surface());
    let recovered_frame = state.compose(106, 30).expect("resized sidebar");
    let recovered_text: String = recovered_frame
        .cells
        .iter()
        .map(|cell| cell.symbol.as_str())
        .collect();
    assert!(recovered_text.contains(" spaces"));
    assert!(recovered_text.contains("LIVE"));
    assert!(!state.hits.panes.is_empty());
    let section_divider = state.hits.sidebar_section_divider;
    state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Left),
        column: section_divider.x + 2,
        row: section_divider.y,
        modifiers: KeyModifiers::empty(),
    })]);
    let split = state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Drag(MouseButton::Left),
        column: section_divider.x + 2,
        row: 20,
        modifiers: KeyModifiers::empty(),
    })]);
    assert!(state.sidebar_section_split > 0.6);
    assert!(split.repaint);
    assert!(!split.resize);
}

#[test]
fn context_menus_capture_stable_targets_and_route_actions() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snapshot()));
    state.set_pane_surface(surface());
    state.compose(106, 20).expect("composed frame");

    let workspace = state.hits.workspaces[0].rect;
    let open_workspace_menu =
        state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
            kind: MouseEventKind::Down(MouseButton::Right),
            column: workspace.x + 2,
            row: workspace.y,
            modifiers: KeyModifiers::empty(),
        })]);
    assert!(open_workspace_menu.actions.is_empty());
    assert!(matches!(
        state.overlay,
        Some(ClientShellOverlay::ContextMenu(ClientContextMenuOverlay {
            target: ClientContextMenuTarget::Workspace { ref workspace_id, .. },
            ..
        })) if workspace_id == "ws_1"
    ));
    let workspace_items = match state.overlay.as_ref() {
        Some(ClientShellOverlay::ContextMenu(menu)) => menu.items(crate::config::UiLanguage::En),
        _ => panic!("workspace context menu"),
    };
    assert!(workspace_items
        .iter()
        .any(|item| item.action == ClientContextMenuAction::NewWorktree));
    state.compose(106, 20).expect("workspace context menu");
    let rename = state.hits.context_menu_rows[0].0;
    state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Left),
        column: rename.x + 1,
        row: rename.y,
        modifiers: KeyModifiers::empty(),
    })]);
    assert!(matches!(
        state.overlay,
        Some(ClientShellOverlay::Rename(ClientRenameOverlay {
            target: ClientRenameTarget::Workspace { ref workspace_id },
            ..
        })) if workspace_id == "ws_1"
    ));

    state.overlay = None;
    state.compose(106, 20).expect("composed frame");
    let pane = state.hits.panes[0].rect;
    state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Right),
        column: pane.x + 1,
        row: pane.y,
        modifiers: KeyModifiers::empty(),
    })]);
    state.compose(106, 20).expect("pane context menu");
    let split_index = match state.overlay.as_ref() {
        Some(ClientShellOverlay::ContextMenu(menu)) => menu
            .items(crate::config::UiLanguage::En)
            .iter()
            .position(|item| item.action == ClientContextMenuAction::SplitRight)
            .expect("split right item"),
        _ => panic!("pane context menu"),
    };
    let split = state.hits.context_menu_rows[split_index].0;
    let outcome =
        state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
            kind: MouseEventKind::Down(MouseButton::Left),
            column: split.x + 1,
            row: split.y,
            modifiers: KeyModifiers::empty(),
        })]);
    let [ClientShellAction::Endpoint { request, .. }] = &outcome.actions[..] else {
        panic!("pane split context action should use endpoint API");
    };
    assert!(matches!(
        &request.method,
        crate::api::schema::Method::PaneSplit(params)
            if params.target_pane_id.as_deref() == Some("pane_1")
                && params.direction == crate::api::schema::SplitDirection::Right
    ));
}

#[test]
fn pane_context_menu_single_pane_offers_turn_init_only() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snapshot()));
    state.set_pane_surface(surface());
    state.compose(106, 20).expect("composed frame");
    let pane = state.hits.panes[0].rect;
    state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Right),
        column: pane.x + 1,
        row: pane.y,
        modifiers: KeyModifiers::empty(),
    })]);
    state.compose(106, 20).expect("pane context menu");
    match state.overlay.as_ref() {
        Some(ClientShellOverlay::ContextMenu(menu)) => {
            let items = menu.items(crate::config::UiLanguage::Ja);
            let actions: Vec<_> = items.iter().map(|item| item.action).collect();
            assert!(actions.contains(&ClientContextMenuAction::TurnInit));
            assert!(!actions.contains(&ClientContextMenuAction::HubTurnRun));
            assert!(!actions.contains(&ClientContextMenuAction::StartTurns));
            // Even a lone pane labeled boss must not offer hub turn-run.
        }
        _ => panic!("pane context menu"),
    }

    // Lone pane labeled boss: still TurnInit only (no HubTurnRun / StartTurns).
    let mut snap = snapshot();
    snap.panes[0].label = Some("boss".into());
    state.set_snapshot(Box::new(snap));
    state.overlay = None;
    state.compose(106, 20).expect("boss single");
    let pane = state.hits.panes[0].rect;
    state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Right),
        column: pane.x + 1,
        row: pane.y,
        modifiers: KeyModifiers::empty(),
    })]);
    match state.overlay.as_ref() {
        Some(ClientShellOverlay::ContextMenu(menu)) => {
            let actions: Vec<_> = menu
                .items(crate::config::UiLanguage::En)
                .iter()
                .map(|item| item.action)
                .collect();
            assert!(actions.contains(&ClientContextMenuAction::TurnInit));
            assert!(!actions.contains(&ClientContextMenuAction::HubTurnRun));
            assert!(!actions.contains(&ClientContextMenuAction::StartTurns));
        }
        _ => panic!("pane context menu"),
    }
}

fn pane_agent(kind: &str) -> ClientShellAgent {
    ClientShellAgent {
        pane_id: "pane_1".into(),
        workspace_id: "ws_1".into(),
        tab_id: "tab_1".into(),
        name: None,
        display_agent: None,
        agent: Some(kind.into()),
        title: None,
        terminal_title: None,
        terminal_title_stripped: None,
        agent_status: crate::api::schema::AgentStatus::Idle,
        state_change_seq: 1,
        state_labels: Vec::new(),
        tokens: Vec::new(),
        focused: true,
    }
}

fn right_click_pane_actions(state: &mut ClientShellState) -> Vec<ClientContextMenuAction> {
    state.overlay = None;
    state.compose(106, 20).expect("frame");
    let pane = state.hits.panes[0].rect;
    state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Right),
        column: pane.x + 1,
        row: pane.y,
        modifiers: KeyModifiers::empty(),
    })]);
    match state.overlay.as_ref() {
        Some(ClientShellOverlay::ContextMenu(menu)) => menu
            .items(crate::config::UiLanguage::Ja)
            .iter()
            .map(|item| item.action)
            .collect(),
        _ => panic!("pane context menu"),
    }
}

#[test]
fn pane_context_menu_single_pane_with_agent_offers_turn_spawn() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snapshot()));
    state.set_pane_surface(surface());
    let actions = right_click_pane_actions(&mut state);
    assert!(!actions.contains(&ClientContextMenuAction::TurnSpawn));

    let mut snap = snapshot();
    snap.agents.push(pane_agent("claude"));
    state.set_snapshot(Box::new(snap));
    let actions = right_click_pane_actions(&mut state);
    assert!(actions.contains(&ClientContextMenuAction::TurnSpawn));
    assert!(actions.contains(&ClientContextMenuAction::TurnInit));
    assert!(!actions.contains(&ClientContextMenuAction::HubTurnRun));
}

#[test]
fn pane_context_menu_offers_dialog_only_for_agent_panes() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snapshot()));
    state.set_pane_surface(surface());
    let actions = right_click_pane_actions(&mut state);
    assert!(!actions.contains(&ClientContextMenuAction::PaneDialog));

    let mut snap = snapshot();
    snap.agents.push(pane_agent("claude"));
    state.set_snapshot(Box::new(snap));
    let actions = right_click_pane_actions(&mut state);
    assert!(actions.contains(&ClientContextMenuAction::PaneDialog));
    assert!(!actions.contains(&ClientContextMenuAction::PaneDialogStop));
}

#[test]
fn pane_context_menu_offers_only_dialog_stop_while_a_dialog_runs() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    let mut snap = snapshot();
    let mut agent = pane_agent("claude");
    agent
        .tokens
        .push(("herdr_dialog".into(), "2/3 ⇄ pane-3".into()));
    snap.agents.push(agent);
    state.set_snapshot(Box::new(snap));
    state.set_pane_surface(surface());
    let actions = right_click_pane_actions(&mut state);
    assert!(actions.contains(&ClientContextMenuAction::PaneDialogStop));
    assert!(!actions.contains(&ClientContextMenuAction::PaneDialog));
    assert!(!actions.contains(&ClientContextMenuAction::TeamStop));
}

#[test]
fn pane_context_menu_offers_team_stop_and_no_dialog_for_team_members() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    let mut snap = snapshot();
    let mut agent = pane_agent("claude");
    agent.tokens.push(("herdr_team".into(), "a1 実行中".into()));
    snap.agents.push(agent);
    state.set_snapshot(Box::new(snap));
    state.set_pane_surface(surface());
    let actions = right_click_pane_actions(&mut state);
    assert!(actions.contains(&ClientContextMenuAction::TeamStop));
    assert!(!actions.contains(&ClientContextMenuAction::PaneDialog));
    assert!(!actions.contains(&ClientContextMenuAction::PaneDialogStop));
    assert!(!actions.contains(&ClientContextMenuAction::TeamStart));
    assert!(actions.contains(&ClientContextMenuAction::TeamBoard));
    state.active_endpoint_id =
        ClientEndpointId::Ssh(crate::client::endpoint::ProfileId::generate());
    state.open_pane_context_menu("pane_1".into(), 1, 1);
    let Some(ClientShellOverlay::ContextMenu(menu)) = state.overlay.as_ref() else {
        panic!("expected remote pane context menu");
    };
    assert!(!menu
        .items(crate::config::UiLanguage::En)
        .iter()
        .any(|item| item.action == ClientContextMenuAction::TeamBoard));
}

/// Leader ``pane_1`` ("lead") plus agent panes a/b/c/d and one plain shell.
fn team_snapshot() -> ClientShellSnapshot {
    let mut snap = snapshot();
    snap.panes[0].label = Some("lead".into());
    for (id, label) in [
        ("pane_2", "a"),
        ("pane_3", "b"),
        ("pane_4", "c"),
        ("pane_5", "d"),
        ("pane_6", "shell"),
    ] {
        let mut pane = snap.panes[0].clone();
        pane.pane_id = id.into();
        pane.label = Some(label.into());
        snap.panes.push(pane);
        if label != "shell" {
            let mut agent = pane_agent("codex");
            agent.pane_id = id.into();
            agent.focused = false;
            snap.agents.push(agent);
        }
    }
    snap.agents.push(pane_agent("claude"));
    snap
}

/// Leader ``pane_1`` plus *agent_count* named agent panes.
fn team_snapshot_n(agent_count: usize) -> ClientShellSnapshot {
    let mut snap = snapshot();
    snap.panes[0].label = Some("lead".into());
    snap.agents.push(pane_agent("claude"));
    for i in 0..agent_count {
        let id = format!("pane_{}", i + 2);
        let mut pane = snap.panes[0].clone();
        pane.pane_id = id.clone();
        pane.label = Some(format!("m{i}"));
        pane.focused = false;
        snap.panes.push(pane);
        let mut agent = pane_agent("codex");
        agent.pane_id = id;
        agent.focused = false;
        snap.agents.push(agent);
    }
    snap
}

fn team_overlay(state: &ClientShellState) -> &ClientStartTurnsOverlay {
    match state.overlay.as_ref() {
        Some(ClientShellOverlay::StartTurns(overlay)) => overlay,
        other => panic!("expected team overlay, got {other:?}"),
    }
}

#[test]
fn pane_context_menu_offers_team_start_for_agent_panes() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    let mut snap = snapshot();
    snap.agents.push(pane_agent("claude"));
    state.set_snapshot(Box::new(snap));
    state.set_pane_surface(surface());
    let actions = right_click_pane_actions(&mut state);
    assert!(actions.contains(&ClientContextMenuAction::TeamStart));
    assert!(!actions.contains(&ClientContextMenuAction::TeamBoard));
}

#[test]
fn pane_context_menu_resumes_the_latest_saved_team_for_its_leader() {
    use std::fs;
    let workdir =
        std::env::temp_dir().join(format!("herdr-team-resume-menu-{}", std::process::id()));
    let run = workdir.join("team-notes/20261211-000001");
    let latest = workdir.join("team-notes/20261211-000002");
    let write_version =
        |dir: &std::path::Path, leader: &str, outcome: &str, step, version| {
            fs::create_dir_all(dir).expect("team directory");
            fs::write(dir.join("tasks.json"), serde_json::json!({
            "schema_version": version,
            "case": "main",
            "goal": "Build the team",
            "outcome": outcome,
            "members": [{"role": "leader", "pane": leader}, {"role": "impl", "pane": "pane_2"}],
            "plans": [{"step": step}],
            "tasks": [],
        }).to_string()).expect("team record");
        };
    let write_run = |dir: &std::path::Path, leader: &str, outcome: &str, step| {
        write_version(dir, leader, outcome, step, 1);
    };
    write_run(&run, "pane_1", "step-limit", 10);
    write_run(&latest, "pane_2", "asking", 19);
    write_run(&workdir.join("team-notes/zzz-backup"), "pane_1", "done", 11);

    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    let mut snap = team_snapshot();
    snap.panes[0].foreground_cwd = Some(workdir.display().to_string());
    snap.panes[1].foreground_cwd = Some(workdir.display().to_string());
    state.set_snapshot(Box::new(snap.clone()));
    state.set_pane_surface(surface());
    let action = ClientContextMenuAction::TeamResume;
    let actions = right_click_pane_actions(&mut state);
    assert!(actions.contains(&ClientContextMenuAction::TeamBoard));
    let index = actions
        .iter()
        .position(|item| *item == action)
        .expect("resume menu action");
    state.activate_context_menu_item(index, &mut ClientShellInput::default());
    assert_eq!(team_overlay(&state).turns.as_str(), "3");
    assert_eq!(
        team_overlay(&state).team_resume.as_ref().unwrap().run_dir,
        run
    );
    state.compose(106, 20).expect("resume overlay");
    assert!(state.hits.start_turns_goal.is_empty());
    assert!(!state.hits.start_turns_turns.is_empty());

    write_version(&latest, "pane_1", "asking", 19, 99);
    assert!(!right_click_pane_actions(&mut state).contains(&action));
    write_version(&latest, "pane_1", "asking", 19, 2);
    let actions = right_click_pane_actions(&mut state);
    let index = actions
        .iter()
        .position(|item| *item == action)
        .expect("ASK menu action");
    state.activate_context_menu_item(index, &mut ClientShellInput::default());
    assert_eq!(team_overlay(&state).turns.as_str(), "1");
    let frame = state.compose(106, 20).expect("ASK overlay");
    let cells = frame.to_ratatui_buffer().unwrap();
    let heading: String = cells.content().iter().map(|cell| cell.symbol()).collect();
    assert!(heading.contains("20261211-000002 · asking · Steps completed 19"));
    assert!(!state.hits.start_turns_goal.is_empty());
    state.insert_start_turns_overlay_text("2");
    state.submit_start_turns(&mut ClientShellInput::default());
    assert!(team_overlay(&state)
        .error
        .as_deref()
        .unwrap()
        .contains("1–1"));
    let (sender, receiver) = std::sync::mpsc::channel();
    state.pending_team_resume = Some(crate::client::shell::start_turns::PendingTeamResume {
        pane_id: "pane_1".into(),
        run_dir: latest.clone(),
        reply: None,
        receiver,
    });
    if let Some(ClientShellOverlay::StartTurns(start)) = state.overlay.as_mut() {
        start.starting = true;
    }
    sender.send(Err("runner lock is held while checking the existing runner claim and waiting for the previous runner to exit endmarker".into())).unwrap();
    assert!(state.tick_endpoint_error(std::time::Instant::now()));
    assert!(!team_overlay(&state).starting);
    assert!(state
        .endpoint_error
        .as_deref()
        .unwrap()
        .contains("runner lock is held"));
    let frame = state.compose(106, 20).expect("wrapped error");
    let cells = frame.to_ratatui_buffer().unwrap();
    let text: String = cells.content().iter().map(|cell| cell.symbol()).collect();
    assert!(text.contains("endmarker"));
    let late = std::time::Instant::now() + std::time::Duration::from_secs(10);
    state.config.toast_delivery = crate::config::ToastDelivery::Herdr;
    state.tick_notifications(late);
    assert!(state.visible_notification.is_none());
    state.route_start_turns_overlay_key(
        &crate::input::TerminalKey::new(KeyCode::Esc, KeyModifiers::NONE),
        &mut ClientShellInput::default(),
    );
    assert!(state.overlay.is_none());
    assert!(state.tick_endpoint_error(late));
    state.tick_notifications(late);
    assert_eq!(
        state.visible_notification.as_ref().unwrap().event.title,
        "Could not resume team"
    );

    let agent = snap
        .agents
        .iter_mut()
        .find(|agent| agent.pane_id == "pane_1")
        .unwrap();
    agent.tokens.push(("herdr_team".into(), "running".into()));
    state.set_snapshot(Box::new(snap.clone()));
    assert!(!right_click_pane_actions(&mut state).contains(&action));
    snap.agents
        .iter_mut()
        .find(|agent| agent.pane_id == "pane_1")
        .unwrap()
        .tokens
        .clear();
    state.set_snapshot(Box::new(snap));
    for (outcome, steps) in [("done", 19), ("running", 19), ("stopped", 20)] {
        write_run(&latest, "pane_1", outcome, steps);
        assert!(!right_click_pane_actions(&mut state).contains(&action));
    }
    write_run(&latest, "pane_1", "stopped", 19);
    let actions = right_click_pane_actions(&mut state);
    assert!(actions.contains(&action));
    let board_index = actions
        .iter()
        .position(|item| *item == ClientContextMenuAction::TeamBoard)
        .unwrap();
    state.activate_context_menu_item(board_index, &mut ClientShellInput::default());
    let Some(ClientShellOverlay::TeamBoard(board)) = state.overlay.as_ref() else {
        panic!("expected team board");
    };
    assert_eq!(board.run_dir, latest);
    let frame = state.compose(106, 24).expect("board frame");
    let cells = frame.to_ratatui_buffer().unwrap();
    let text: String = cells.content().iter().map(|cell| cell.symbol()).collect();
    assert!(text.contains("Team status"));
    assert!(text.contains("20261211-000002 · stopped · Step 19/—"));
    // The requested pane is now only a worker in the newest record.
    state.open_pane_context_menu("pane_2".into(), 0, 0);
    let Some(ClientShellOverlay::ContextMenu(menu)) = state.overlay.as_ref() else {
        panic!("expected worker context menu");
    };
    assert!(!menu
        .items(crate::config::UiLanguage::Ja)
        .iter()
        .any(|item| item.action == action));
    for suffix in 10..30 {
        write_run(
            &workdir.join(format!("team-notes/20261211-0000{suffix}")),
            "another_leader",
            "stopped",
            2,
        );
    }
    assert!(!right_click_pane_actions(&mut state).contains(&action));
    fs::remove_dir_all(workdir).expect("remove team fixture");
}

#[test]
fn team_overlay_picks_agent_panes_roles_and_modes() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(team_snapshot()));
    state.set_pane_surface(surface());
    state.open_start_turns_overlay("pane_1".into(), ClientStartTurnsMode::Team);
    let overlay = team_overlay(&state);
    assert_eq!(overlay.team_leader, "lead");
    assert_eq!(overlay.team_candidates, vec!["a", "b", "c", "d"]);
    assert_eq!(overlay.team.len(), 1);
    assert_eq!(
        (overlay.team[0].pane.as_str(), overlay.team[0].write),
        ("a", true)
    );
    assert_eq!(overlay.turns.as_str(), "10");

    state.compose(106, 20).expect("team overlay");
    assert!(state
        .hits
        .team_hits
        .iter()
        .any(|(_, hit)| *hit == ClientTeamHit::Add));
    state.click_team_hit(ClientTeamHit::Add);
    state.click_team_hit(ClientTeamHit::Add);
    state.click_team_hit(ClientTeamHit::Add);
    state.click_team_hit(ClientTeamHit::Add);
    let overlay = team_overlay(&state);
    let panes: Vec<_> = overlay.team.iter().map(|row| row.pane.as_str()).collect();
    assert_eq!(panes, vec!["a", "b", "c", "d"]);
    assert!(overlay
        .error
        .as_deref()
        .is_some_and(|e| e.contains("no other free AI pane")));

    // Cycling skips panes other rows use: only "a" ↔ (taken) so stays put.
    state.click_team_hit(ClientTeamHit::Remove(3));
    state.click_team_hit(ClientTeamHit::Remove(2));
    state.click_team_hit(ClientTeamHit::PaneNext(0));
    assert_eq!(team_overlay(&state).team[0].pane, "c");

    // Rows start on "auto" (write); presets switch read/write and the mode
    // can be flipped by hand.
    assert_eq!(
        (
            team_overlay(&state).team[1].role,
            team_overlay(&state).team[1].write
        ),
        (0, true)
    );
    state.click_team_hit(ClientTeamHit::RoleNext(1));
    state.click_team_hit(ClientTeamHit::RoleNext(1));
    let row = &team_overlay(&state).team[1];
    assert_eq!((row.role, row.write), (2, false));
    state.click_team_hit(ClientTeamHit::Mode(1));
    assert!(team_overlay(&state).team[1].write);

    // Keyboard: goal, then submit runs validation before launching.
    state.focus_start_turns_field(ClientStartTurnsField::Goal);
    state.submit_start_turns(&mut ClientShellInput::default());
    assert_eq!(
        team_overlay(&state).error.as_deref(),
        Some("goal is required")
    );
    state.insert_start_turns_overlay_text("ship it");
    // Custom role: pick it with ←/→ and type an invalid key.
    state.focus_start_turns_field(ClientStartTurnsField::MemberRole(0));
    // auto is first, so one step back wraps to "custom".
    state.click_team_hit(ClientTeamHit::RolePrev(0));
    let row = &team_overlay(&state).team[0];
    assert_eq!(row.role, super::start_turns::TEAM_ROLE_CUSTOM);
    state.insert_start_turns_overlay_text("Legal");
    state.submit_start_turns(&mut ClientShellInput::default());
    assert!(team_overlay(&state)
        .error
        .as_deref()
        .is_some_and(|e| e.contains("role must be lowercase")));
    // "+"/"-" on a picker field add and remove rows.
    state.focus_start_turns_field(ClientStartTurnsField::MemberPane(1));
    state.insert_start_turns_overlay_text("-");
    assert_eq!(team_overlay(&state).team.len(), 1);
    state.insert_start_turns_overlay_text("+");
    assert_eq!(team_overlay(&state).team.len(), 2);
}

#[test]
fn team_overlay_shows_roles_in_the_ui_language() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.config.language = crate::config::UiLanguage::Ja;
    state.set_snapshot(Box::new(team_snapshot()));
    state.set_pane_surface(surface());
    state.open_start_turns_overlay("pane_1".into(), ClientStartTurnsMode::Team);
    state.click_team_hit(ClientTeamHit::Add);
    state.click_team_hit(ClientTeamHit::RoleNext(1));
    state.click_team_hit(ClientTeamHit::RoleNext(1));
    let frame = state.compose(106, 24).expect("team overlay");
    let buffer = frame.to_ratatui_buffer().expect("buffer");
    // Full-width glyphs leave a blank continuation cell; drop blanks.
    let text: String = buffer
        .content()
        .iter()
        .map(|cell| cell.symbol())
        .filter(|symbol| !symbol.trim().is_empty())
        .collect();
    for label in ["役割", "おまかせ", "レビュー", "書込", "読取", "リーダー"] {
        assert!(text.contains(label), "missing {label}");
    }
    // The launch still uses the ASCII role keys.
    let overlay = team_overlay(&state);
    let (_, _, specs) =
        super::start_turns::validate_team_form("g", "6", &overlay.team, &overlay.team_candidates)
            .expect("valid");
    assert_eq!(specs, vec!["a=auto:write", "b=review:read"]);
}

#[test]
fn team_overlay_keeps_control_rows_apart_with_five_members() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(team_snapshot_n(6)));
    state.set_pane_surface(surface());
    state.open_start_turns_overlay("pane_1".into(), ClientStartTurnsMode::Team);
    for _ in 0..4 {
        state.click_team_hit(ClientTeamHit::Add);
    }
    assert_eq!(team_overlay(&state).team.len(), 5);
    state.compose(106, 24).expect("five-member team overlay");
    let member_ys: Vec<u16> = state
        .hits
        .team_hits
        .iter()
        .filter_map(|(rect, hit)| match hit {
            ClientTeamHit::Pane(_) => Some(rect.y),
            _ => None,
        })
        .collect();
    assert_eq!(member_ys.len(), 5);
    let add_y = state
        .hits
        .team_hits
        .iter()
        .find(|(_, hit)| *hit == ClientTeamHit::Add)
        .map(|(rect, _)| rect.y)
        .expect("add row");
    assert!(member_ys.iter().all(|y| *y < add_y));
    assert!(state.hits.overlay_primary.y > add_y);
    assert!(state.hits.start_turns_goal.y < member_ys[0]);
}

#[test]
fn team_overlay_scrolls_members_when_the_window_is_short() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(team_snapshot_n(7)));
    state.set_pane_surface(surface());
    state.open_start_turns_overlay("pane_1".into(), ClientStartTurnsMode::Team);
    for _ in 0..5 {
        state.click_team_hit(ClientTeamHit::Add);
    }
    assert_eq!(team_overlay(&state).team.len(), 6);
    // Height 18 cannot grow the form for 6 members; the list must scroll
    // instead of collapsing to the too-small message.
    let frame = state.compose(106, 18).expect("short team overlay");
    let buffer = frame.to_ratatui_buffer().expect("buffer");
    let text: String = buffer.content().iter().map(|cell| cell.symbol()).collect();
    assert!(
        !text.contains("too small") && !text.contains("do not fit"),
        "form stayed operable: {text}"
    );
    assert!(state.hits.overlay_primary.width > 0);
    assert!(state
        .hits
        .team_hits
        .iter()
        .any(|(_, hit)| matches!(hit, ClientTeamHit::Pane(_))));
    assert!(state
        .hits
        .team_hits
        .iter()
        .any(|(_, hit)| *hit == ClientTeamHit::Add));

    state.focus_start_turns_field(ClientStartTurnsField::MemberPane(5));
    state.compose(106, 18).expect("focused last member");
    assert!(state
        .hits
        .team_hits
        .iter()
        .any(|(_, hit)| *hit == ClientTeamHit::Pane(5)));
    state.scroll_team_members(-1);
    assert_eq!(
        team_overlay(&state).focused,
        ClientStartTurnsField::MemberPane(4)
    );
}

#[test]
fn team_overlay_without_other_agents_cannot_start() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    let mut snap = snapshot();
    snap.agents.push(pane_agent("claude"));
    state.set_snapshot(Box::new(snap));
    state.set_pane_surface(surface());
    state.open_start_turns_overlay("pane_1".into(), ClientStartTurnsMode::Team);
    assert!(team_overlay(&state).team.is_empty());
    state.compose(106, 20).expect("team overlay");
    state.insert_start_turns_overlay_text("goal");
    state.submit_start_turns(&mut ClientShellInput::default());
    assert!(team_overlay(&state)
        .error
        .as_deref()
        .is_some_and(|e| e.contains("no other pane runs an AI agent")));
}

#[test]
fn dialog_overlay_shows_target_field_and_validates_it() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    let mut snap = snapshot();
    snap.panes[0].label = Some("me".into());
    state.set_snapshot(Box::new(snap));
    state.set_pane_surface(surface());
    state.open_start_turns_overlay("pane_1".into(), ClientStartTurnsMode::Dialog);
    state.compose(106, 20).expect("dialog overlay");
    assert!(state.hits.start_turns_reports.width > 0);
    state.insert_start_turns_overlay_text("compare designs");
    state.submit_start_turns(&mut ClientShellInput::default());
    let error = |state: &ClientShellState| match state.overlay.as_ref() {
        Some(ClientShellOverlay::StartTurns(overlay)) => overlay.error.clone(),
        other => panic!("expected dialog overlay, got {other:?}"),
    };
    assert_eq!(
        error(&state).as_deref(),
        Some("target pane name is required")
    );

    state.focus_start_turns_field(ClientStartTurnsField::Reports);
    state.insert_start_turns_overlay_text("me");
    state.submit_start_turns(&mut ClientShellInput::default());
    assert_eq!(
        error(&state).as_deref(),
        Some("target must be another pane")
    );
}

#[test]
fn turn_spawn_overlay_has_reports_field_and_validates_it() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snapshot()));
    state.set_pane_surface(surface());
    state.open_start_turns_overlay("pane_1".into(), ClientStartTurnsMode::Spawn);
    state.compose(106, 20).expect("spawn overlay");
    assert!(state.hits.start_turns_reports.width > 0);
    match state.overlay.as_ref() {
        Some(ClientShellOverlay::StartTurns(overlay)) => {
            assert_eq!(overlay.reports.as_str(), "3");
        }
        other => panic!("expected spawn overlay, got {other:?}"),
    }
    state.insert_start_turns_overlay_text("build the team");
    state.focus_start_turns_field(ClientStartTurnsField::Reports);
    if let Some(ClientShellOverlay::StartTurns(overlay)) = state.overlay.as_mut() {
        assert_eq!(overlay.focused, ClientStartTurnsField::Reports);
        overlay.reports = TextEditor::new("0", true);
    }
    state.submit_start_turns(&mut ClientShellInput::default());
    match state.overlay.as_ref() {
        Some(ClientShellOverlay::StartTurns(overlay)) => {
            assert_eq!(overlay.error.as_deref(), Some("reports must be at least 1"));
            assert!(!overlay.starting);
        }
        other => panic!("expected reports validation error, got {other:?}"),
    }

    // Hub mode never focuses or shows the reports field.
    state.open_start_turns_overlay("pane_1".into(), ClientStartTurnsMode::LeaderHub);
    state.focus_start_turns_field(ClientStartTurnsField::Reports);
    state.compose(106, 20).expect("hub overlay");
    assert_eq!(state.hits.start_turns_reports.width, 0);
    if let Some(ClientShellOverlay::StartTurns(overlay)) = state.overlay.as_ref() {
        assert_eq!(overlay.focused, ClientStartTurnsField::Goal);
    }
}

#[test]
fn hub_turn_run_overlay_validates_goal_and_turns() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snapshot()));
    state.set_pane_surface(surface());
    state.open_start_turns_overlay("pane_1".into(), ClientStartTurnsMode::LeaderHub);
    match state.overlay.as_ref() {
        Some(ClientShellOverlay::StartTurns(overlay)) => {
            assert_eq!(overlay.mode, ClientStartTurnsMode::LeaderHub);
            assert_eq!(overlay.turns.as_str(), "3");
        }
        other => panic!("expected hub overlay, got {other:?}"),
    }
    state.compose(106, 20).expect("hub overlay");
    assert!(state.hits.start_turns_goal.width > 0);

    state.submit_start_turns(&mut ClientShellInput::default());
    match state.overlay.as_ref() {
        Some(ClientShellOverlay::StartTurns(overlay)) => {
            assert_eq!(overlay.error.as_deref(), Some("goal is required"));
        }
        other => panic!("expected validation error, got {other:?}"),
    }

    state.insert_start_turns_overlay_text("stabilize turns UX");
    state.focus_start_turns_field(ClientStartTurnsField::Turns);
    if let Some(ClientShellOverlay::StartTurns(overlay)) = state.overlay.as_mut() {
        overlay.turns = TextEditor::new("11", true);
    }
    state.submit_start_turns(&mut ClientShellInput::default());
    match state.overlay.as_ref() {
        Some(ClientShellOverlay::StartTurns(overlay)) => {
            assert!(overlay
                .error
                .as_deref()
                .is_some_and(|error| error.contains("turns must be")));
        }
        other => panic!("expected turns validation error, got {other:?}"),
    }
}

#[test]
fn global_menu_opens_from_sidebar_and_routes_client_actions() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snapshot()));
    state.set_pane_surface(surface());
    state.compose(106, 30).expect("shell frame");
    let launcher = state.hits.global_launcher;
    assert_ne!(launcher, Rect::default());

    let open = state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Left),
        column: launcher.x,
        row: launcher.y,
        modifiers: KeyModifiers::empty(),
    })]);
    assert!(open.repaint);
    let menu = state.compose(106, 30).expect("global menu");
    let text = menu
        .cells
        .chunks(menu.width as usize)
        .map(|row| {
            row.iter()
                .map(|cell| cell.symbol.as_str())
                .collect::<String>()
        })
        .collect::<Vec<_>>()
        .join("\n");
    assert!(text.contains("settings"));
    assert!(text.contains("language"));
    assert!(text.contains("keybinds"));
    assert!(text.contains("reload config"));
    assert!(text.contains("detach"));

    let keybinds = state.hits.global_menu_rows[2].0;
    let help = state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Left),
        column: keybinds.x,
        row: keybinds.y,
        modifiers: KeyModifiers::empty(),
    })]);
    assert!(help.actions.is_empty());
    assert!(matches!(state.overlay, Some(ClientShellOverlay::Help(_))));

    state.overlay = Some(ClientShellOverlay::GlobalMenu(ClientGlobalMenuOverlay {
        highlighted: 4,
    }));
    let detach = state.handle_input_bytes(b"\r");
    assert!(detach.detach);
    assert!(state.overlay.is_none());
}

#[test]
fn new_tab_overlay_owns_text_cursor_and_submits_public_api_request() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snapshot()));
    state.set_pane_surface(surface());
    let mut open = ClientShellInput::default();
    state.record_binding(
        crate::input::KeybindMatch::Action(crate::input::KeybindAction::NewTab),
        &mut open,
    );
    assert!(open.actions.is_empty());
    let frame = state.compose(106, 20).expect("new tab overlay");
    let text = frame
        .cells
        .chunks(frame.width as usize)
        .map(|row| {
            row.iter()
                .map(|cell| cell.symbol.as_str())
                .collect::<String>()
        })
        .collect::<Vec<_>>()
        .join("\n");
    assert!(text.contains("new tab"));
    assert!(text.contains("save"));
    let restored = frame.to_ratatui_buffer().expect("overlay frame");
    assert!(!restored
        .cell((26, 7))
        .expect("overlay title cell")
        .modifier
        .contains(Modifier::DIM));
    assert!(frame.cursor.as_ref().is_some_and(|cursor| cursor.visible));

    assert!(state.handle_input_bytes(b"logs").actions.is_empty());
    let create = state.handle_input_bytes(b"\r");
    let [ClientShellAction::Endpoint { request, .. }] = &create.actions[..] else {
        panic!("new tab save should use endpoint API");
    };
    assert!(matches!(
        &request.method,
        crate::api::schema::Method::TabCreate(params)
            if params.workspace_id.as_deref() == Some("ws_1")
                && params.label.as_deref() == Some("logs")
    ));
    assert!(state.overlay.is_none());
}

#[test]
fn close_confirmation_error_becomes_client_owned_overlay_and_stable_workspace_close() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snapshot()));
    state.set_pane_surface(surface());
    let mut close = ClientShellInput::default();
    // Exercise the server error fallback directly: last-pane keybindings now
    // confirm locally before issuing a request.
    state.push_endpoint_method(
        crate::api::schema::Method::PaneClose(crate::api::schema::PaneTarget {
            pane_id: "pane_1".into(),
        }),
        &mut close,
    );
    let [ClientShellAction::Endpoint { request, .. }] = &close.actions[..] else {
        panic!("pane close should use endpoint API");
    };
    let request_id = request.id.clone();
    assert!(
        state
            .handle_endpoint_result(
                "boot-1",
                &request_id,
                Err(ClientShellEndpointError {
                    code: Some("confirmation_required".into()),
                    message: "confirmation required".into(),
                }),
            )
            .0
    );
    let frame = state.compose(106, 20).expect("confirmation overlay");
    let text = frame
        .cells
        .chunks(frame.width as usize)
        .map(|row| {
            row.iter()
                .map(|cell| cell.symbol.as_str())
                .collect::<String>()
        })
        .collect::<Vec<_>>()
        .join("\n");
    assert!(text.contains("Close workspace?"));
    assert!(text.contains("1 pane"));

    let confirm = state.handle_input_bytes(b"\r");
    let [ClientShellAction::Endpoint { request, .. }] = &confirm.actions[..] else {
        panic!("confirmation should use endpoint API");
    };
    assert!(matches!(
        &request.method,
        crate::api::schema::Method::WorkspaceClose(params)
            if params.workspace_id == "ws_1" && !params.close_group
    ));
}

#[test]
fn pane_context_menu_offers_hub_turn_run_for_boss_label() {
    let mut snap = snapshot();
    snap.panes[0].label = Some("boss".into());
    // Simulate a multi-pane tab so TurnInit is hidden and HubTurnRun shows.
    snap.panes.push(ClientShellPane {
        pane_id: "pane_2".into(),
        workspace_id: "ws_1".into(),
        tab_id: "tab_1".into(),
        label: Some("agent-a".into()),
        cwd: Some("/repo".into()),
        foreground_cwd: Some("/repo".into()),
        focused: false,
        right_click_passthrough: false,
    });
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snap));
    state.set_pane_surface(surface());
    state.compose(106, 20).expect("composed frame");
    let pane = state.hits.panes[0].rect;
    state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Right),
        column: pane.x + 1,
        row: pane.y,
        modifiers: KeyModifiers::empty(),
    })]);
    let items = match state.overlay.as_ref() {
        Some(ClientShellOverlay::ContextMenu(menu)) => menu.items(crate::config::UiLanguage::Ja),
        _ => panic!("pane context menu"),
    };
    assert!(items
        .iter()
        .any(|item| item.action == ClientContextMenuAction::HubTurnRun));
    assert!(items
        .iter()
        .any(|item| item.action == ClientContextMenuAction::HubTurnStop));
    assert!(!items
        .iter()
        .any(|item| item.action == ClientContextMenuAction::TurnInit));
    assert!(!items
        .iter()
        .any(|item| item.action == ClientContextMenuAction::StartTurns));
    assert_eq!(
        items
            .iter()
            .find(|item| item.action == ClientContextMenuAction::HubTurnRun)
            .map(|item| item.label),
        Some("ターン開始...")
    );

    let hub_index = items
        .iter()
        .position(|item| item.action == ClientContextMenuAction::HubTurnRun)
        .expect("hub item");
    state.compose(106, 20).expect("menu rows");
    let hit = state.hits.context_menu_rows[hub_index].0;
    state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Left),
        column: hit.x + 1,
        row: hit.y,
        modifiers: KeyModifiers::empty(),
    })]);
    match state.overlay.as_ref() {
        Some(ClientShellOverlay::StartTurns(overlay)) => {
            assert_eq!(overlay.mode, ClientStartTurnsMode::LeaderHub);
            assert_eq!(overlay.turns.as_str(), "3");
        }
        other => panic!("expected hub start overlay, got {other:?}"),
    }
}

#[test]
fn pane_context_menu_turn_init_only_when_single_pane() {
    let mut snap = snapshot();
    snap.panes.push(ClientShellPane {
        pane_id: "pane_2".into(),
        workspace_id: "ws_1".into(),
        tab_id: "tab_1".into(),
        label: None,
        cwd: Some("/repo".into()),
        foreground_cwd: Some("/repo".into()),
        focused: false,
        right_click_passthrough: false,
    });
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snap));
    state.set_pane_surface(surface());
    state.compose(106, 20).expect("composed");
    let pane = state.hits.panes[0].rect;
    state.handle_raw_events(vec![RawInputEvent::Mouse(crossterm::event::MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Right),
        column: pane.x + 1,
        row: pane.y,
        modifiers: KeyModifiers::empty(),
    })]);
    match state.overlay.as_ref() {
        Some(ClientShellOverlay::ContextMenu(menu)) => {
            let items = menu.items(crate::config::UiLanguage::En);
            assert!(!items
                .iter()
                .any(|item| item.action == ClientContextMenuAction::TurnInit));
        }
        _ => panic!("pane context menu"),
    }
}

#[test]
fn agent_pane_context_menu_hides_hub_and_self_evolve() {
    let mut snap = snapshot();
    snap.panes[0].label = Some("boss".into());
    snap.panes.push(ClientShellPane {
        pane_id: "pane_2".into(),
        workspace_id: "ws_1".into(),
        tab_id: "tab_1".into(),
        label: Some("agent-a".into()),
        cwd: Some("/repo".into()),
        foreground_cwd: Some("/repo".into()),
        focused: false,
        right_click_passthrough: false,
    });
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snap));
    // Open menu on agent-a without relying on hit-testing two panes.
    state.open_pane_context_menu("pane_2".into(), 10, 10);
    match state.overlay.as_ref() {
        Some(ClientShellOverlay::ContextMenu(menu)) => {
            let actions: Vec<_> = menu
                .items(crate::config::UiLanguage::Ja)
                .iter()
                .map(|item| item.action)
                .collect();
            assert!(!actions.contains(&ClientContextMenuAction::TurnInit));
            assert!(!actions.contains(&ClientContextMenuAction::HubTurnRun));
            assert!(!actions.contains(&ClientContextMenuAction::StartTurns));
        }
        _ => panic!("pane context menu"),
    }
}

#[test]
fn turn_spawn_overlay_keeps_reports_field_visible_when_narrow() {
    let mut state = ClientShellState::new(ClientShellConfig::from_config(&Config::default()));
    state.set_snapshot(Box::new(snapshot()));
    state.set_pane_surface(surface());
    state.open_start_turns_overlay("pane_1".into(), ClientStartTurnsMode::Spawn);
    state.compose(38, 20).expect("narrow spawn overlay");
    let reports = state.hits.start_turns_reports;
    assert!(
        reports.width > 0,
        "reports field must stay visible when narrow"
    );
    let turns = state.hits.start_turns_turns;
    assert!(
        reports.y > turns.y,
        "narrow layout puts reports below turns"
    );
}
