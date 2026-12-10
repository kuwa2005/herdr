use super::*;
use crate::i18n::{t, Msg};

impl ClientContextMenuOverlay {
    pub(super) fn items(&self, language: crate::config::UiLanguage) -> Vec<ClientContextMenuItem> {
        use ClientContextMenuAction as Action;

        let item = |msg, action| ClientContextMenuItem {
            label: t(language, msg),
            action,
        };
        match &self.target {
            ClientContextMenuTarget::Workspace { is_git: false, .. } => {
                vec![
                    item(Msg::CtxRename, Action::Rename),
                    item(Msg::CtxClose, Action::Close),
                ]
            }
            ClientContextMenuTarget::Workspace {
                is_linked_worktree: false,
                has_worktree_children: false,
                ..
            } => vec![
                item(Msg::CtxRename, Action::Rename),
                item(Msg::CtxClose, Action::Close),
                item(Msg::CtxNewWorktree, Action::NewWorktree),
                item(Msg::CtxOpenWorktree, Action::OpenWorktree),
            ],
            ClientContextMenuTarget::Workspace {
                is_linked_worktree: true,
                ..
            } => vec![
                item(Msg::CtxRename, Action::Rename),
                item(Msg::CtxClose, Action::Close),
                item(Msg::CtxRemoveWorktree, Action::RemoveWorktree),
            ],
            ClientContextMenuTarget::Workspace {
                has_worktree_children: true,
                close_group,
                collapsed,
                ..
            } => vec![
                item(Msg::CtxRename, Action::Rename),
                item(
                    if *close_group {
                        Msg::CtxCloseGroup
                    } else {
                        Msg::CtxClose
                    },
                    Action::Close,
                ),
                item(Msg::CtxNewWorktree, Action::NewWorktree),
                item(Msg::CtxOpenWorktree, Action::OpenWorktree),
                item(
                    if *collapsed {
                        Msg::CtxExpand
                    } else {
                        Msg::CtxCollapse
                    },
                    Action::ToggleGroup,
                ),
            ],
            ClientContextMenuTarget::Tab { .. } => vec![
                item(Msg::CtxNewTab, Action::NewTab),
                item(Msg::CtxRename, Action::Rename),
                item(Msg::CtxClose, Action::Close),
            ],
            ClientContextMenuTarget::Pane {
                source_pane_id,
                has_manual_label,
                right_click_passthrough,
                single_pane_tab,
                is_hub_leader,
                has_agent,
                in_dialog,
                in_team,
                team_resume,
                team_board_available,
                ..
            } => {
                let mut items = vec![item(Msg::CtxRenamePane, Action::RenamePane)];
                if *has_manual_label {
                    items.push(item(Msg::CtxClearPaneName, Action::ClearPaneName));
                }
                if source_pane_id.is_some() {
                    items.push(item(Msg::CtxSwapWithFocused, Action::SwapWithFocusedPane));
                }
                items.extend([
                    item(Msg::CtxSplitRight, Action::SplitRight),
                    item(Msg::CtxSplitDown, Action::SplitDown),
                    item(Msg::CtxZoom, Action::Zoom),
                    item(
                        if *right_click_passthrough {
                            Msg::CtxUseHerdrRightClick
                        } else {
                            Msg::CtxSendRightClicksToPane
                        },
                        Action::ToggleRightClickPassthrough,
                    ),
                ]);
                // Leader-hub only (no self-evolve / slash-command menu entries).
                if *single_pane_tab {
                    // Agent already running here: auto-build the team from it.
                    if *has_agent {
                        items.push(item(Msg::CtxTurnSpawn, Action::TurnSpawn));
                    }
                    items.push(item(Msg::CtxTurnInit, Action::TurnInit));
                }
                // Boss pane after init (multi-pane tab). Never on a lone pane.
                if *is_hub_leader && !*single_pane_tab {
                    items.push(item(Msg::CtxHubTurnRun, Action::HubTurnRun));
                    items.push(item(Msg::CtxHubTurnStop, Action::HubTurnStop));
                }
                // Agent-to-agent conversation, addressed by pane name. While a
                // dialog runs, offer only its stop (never start and stop).
                if *in_dialog {
                    items.push(item(Msg::CtxPaneDialogStop, Action::PaneDialogStop));
                } else if *has_agent && !*in_team {
                    items.push(item(Msg::CtxPaneDialog, Action::PaneDialog));
                    items.push(item(Msg::CtxTeamStart, Action::TeamStart));
                }
                // Team members (any of them) can stop the running team.
                if *in_team {
                    items.push(item(Msg::CtxTeamStop, Action::TeamStop));
                } else if !*in_dialog && *has_agent && team_resume.is_some() {
                    items.push(item(Msg::CtxTeamResume, Action::TeamResume));
                }
                if *team_board_available {
                    items.push(item(Msg::CtxTeamBoard, Action::TeamBoard));
                }
                items.push(item(Msg::CtxClosePane, Action::ClosePane));
                items
            }
        }
    }
}

impl ClientShellState {
    pub(super) fn open_workspace_context_menu(&mut self, workspace_id: String, x: u16, y: u16) {
        let Some(snapshot) = self.snapshot.as_deref() else {
            return;
        };
        let Some(workspace) = snapshot
            .workspaces
            .iter()
            .find(|workspace| workspace.workspace_id == workspace_id)
        else {
            return;
        };
        let worktree = workspace.worktree.as_ref();
        let has_worktree_children = worktree.is_some_and(|worktree| {
            !worktree.is_linked_worktree
                && snapshot.workspaces.iter().any(|candidate| {
                    candidate.worktree.as_ref().is_some_and(|candidate| {
                        candidate.key == worktree.key && candidate.is_linked_worktree
                    })
                })
        });
        let close_group = super::sidebar::workspace_close_is_group(snapshot, workspace);
        let collapsed = worktree.is_some_and(|worktree| {
            self.group_is_collapsed(&self.active_endpoint_id, &worktree.key)
        });
        self.overlay = Some(ClientShellOverlay::ContextMenu(ClientContextMenuOverlay {
            target: ClientContextMenuTarget::Workspace {
                workspace_id,
                is_git: worktree.is_some() || workspace.branch.is_some(),
                is_linked_worktree: worktree.is_some_and(|worktree| worktree.is_linked_worktree),
                has_worktree_children,
                close_group,
                collapsed,
            },
            x,
            y,
            highlighted: 0,
        }));
    }

    pub(super) fn open_tab_context_menu(&mut self, tab_id: String, x: u16, y: u16) {
        let Some(tab) = self
            .snapshot
            .as_deref()
            .and_then(|snapshot| snapshot.tabs.iter().find(|tab| tab.tab_id == tab_id))
        else {
            return;
        };
        self.overlay = Some(ClientShellOverlay::ContextMenu(ClientContextMenuOverlay {
            target: ClientContextMenuTarget::Tab {
                tab_id,
                workspace_id: tab.workspace_id.clone(),
            },
            x,
            y,
            highlighted: 0,
        }));
    }

    pub(super) fn open_pane_context_menu(&mut self, pane_id: String, x: u16, y: u16) {
        let Some(snapshot) = self.snapshot.as_deref() else {
            return;
        };
        let Some(pane) = snapshot.panes.iter().find(|pane| pane.pane_id == pane_id) else {
            return;
        };
        let source_pane_id = snapshot
            .focused_pane_id
            .clone()
            .filter(|focused| focused != &pane_id);
        let tab_id = pane.tab_id.as_str();
        let single_pane_tab = snapshot
            .panes
            .iter()
            .filter(|candidate| candidate.tab_id == tab_id)
            .count()
            == 1;
        let pane_agent = snapshot
            .agents
            .iter()
            .find(|agent| agent.pane_id == pane_id);
        let agent_name = pane_agent.and_then(|agent| agent.name.as_deref());
        let has_agent = pane_agent
            .and_then(|agent| agent.agent.as_deref())
            .is_some_and(|kind| !kind.trim().is_empty());
        let has_token = |token: &str| {
            pane_agent.is_some_and(|agent| {
                agent
                    .tokens
                    .iter()
                    .any(|(name, value)| name == token && !value.is_empty())
            })
        };
        let in_dialog = has_token(super::start_turns::DIALOG_METADATA_TOKEN);
        let in_team = has_token(super::start_turns::TEAM_METADATA_TOKEN);
        let is_hub_leader = pane
            .label
            .as_deref()
            .or(agent_name)
            .is_some_and(|name| name == "boss");
        let team_resume =
            (has_agent && !in_team && !in_dialog && self.active_endpoint_id.is_local())
                .then(|| super::start_turns::find_team_resume(self, &pane_id))
                .flatten();
        let team_board_available =
            self.active_endpoint_id.is_local() && (in_team || team_resume.is_some());
        self.overlay = Some(ClientShellOverlay::ContextMenu(ClientContextMenuOverlay {
            target: ClientContextMenuTarget::Pane {
                pane_id,
                workspace_id: pane.workspace_id.clone(),
                source_pane_id,
                has_manual_label: pane.label.is_some(),
                right_click_passthrough: pane.right_click_passthrough,
                single_pane_tab,
                is_hub_leader,
                has_agent,
                in_dialog,
                in_team,
                team_resume,
                team_board_available,
            },
            x,
            y,
            highlighted: 0,
        }));
    }

    pub(super) fn move_context_menu_selection(&mut self, delta: isize) {
        let language = self.config.language;
        let Some(ClientShellOverlay::ContextMenu(menu)) = self.overlay.as_mut() else {
            return;
        };
        let item_count = menu.items(language).len();
        if item_count == 0 {
            return;
        }
        menu.highlighted = (menu.highlighted as isize + delta)
            .clamp(0, item_count.saturating_sub(1) as isize) as usize;
    }

    pub(super) fn activate_context_menu_item(
        &mut self,
        index: usize,
        outcome: &mut ClientShellInput,
    ) {
        let Some(ClientShellOverlay::ContextMenu(menu)) = self.overlay.take() else {
            return;
        };
        let Some(action) = menu
            .items(self.config.language)
            .get(index)
            .map(|item| item.action)
        else {
            outcome.repaint = true;
            return;
        };
        match menu.target {
            ClientContextMenuTarget::Workspace {
                workspace_id,
                close_group,
                ..
            } => self.activate_workspace_context_action(workspace_id, close_group, action, outcome),
            ClientContextMenuTarget::Tab {
                tab_id,
                workspace_id,
            } => self.activate_tab_context_action(tab_id, workspace_id, action, outcome),
            ClientContextMenuTarget::Pane {
                pane_id,
                in_team,
                team_resume,
                ..
            } if action == ClientContextMenuAction::TeamBoard => {
                self.open_team_board(&pane_id, in_team, team_resume);
            }
            ClientContextMenuTarget::Pane {
                pane_id,
                team_resume,
                ..
            } if action == ClientContextMenuAction::TeamResume => {
                if let Some(resume) = team_resume {
                    self.open_team_resume_overlay(pane_id, resume);
                }
            }
            ClientContextMenuTarget::Pane {
                pane_id,
                workspace_id,
                source_pane_id,
                right_click_passthrough,
                ..
            } => self.activate_pane_context_action(
                pane_id,
                workspace_id,
                source_pane_id,
                right_click_passthrough,
                action,
                outcome,
            ),
        }
        outcome.repaint = true;
    }

    fn activate_workspace_context_action(
        &mut self,
        workspace_id: String,
        close_group: bool,
        action: ClientContextMenuAction,
        outcome: &mut ClientShellInput,
    ) {
        use crate::input::KeybindAction;

        match action {
            ClientContextMenuAction::Rename => {
                let label = self
                    .snapshot
                    .as_deref()
                    .and_then(|snapshot| {
                        snapshot
                            .workspaces
                            .iter()
                            .find(|workspace| workspace.workspace_id == workspace_id)
                    })
                    .map(|workspace| workspace.label.clone());
                if let Some(label) = label {
                    self.overlay = Some(ClientShellOverlay::Rename(ClientRenameOverlay {
                        title: "rename workspace",
                        input: TextEditor::new(&label, false),
                        target: ClientRenameTarget::Workspace { workspace_id },
                    }));
                }
            }
            ClientContextMenuAction::Close => {
                self.request_workspace_close(workspace_id, Some(close_group), outcome);
            }
            ClientContextMenuAction::NewWorktree => {
                self.begin_worktree_action_for(KeybindAction::NewWorktree, workspace_id, outcome)
            }
            ClientContextMenuAction::OpenWorktree => {
                self.begin_worktree_action_for(KeybindAction::OpenWorktree, workspace_id, outcome)
            }
            ClientContextMenuAction::RemoveWorktree => {
                self.begin_worktree_action_for(KeybindAction::RemoveWorktree, workspace_id, outcome)
            }
            ClientContextMenuAction::ToggleGroup => {
                let key = self.snapshot.as_deref().and_then(|snapshot| {
                    snapshot
                        .workspaces
                        .iter()
                        .find(|workspace| workspace.workspace_id == workspace_id)
                        .and_then(|workspace| workspace.worktree.as_ref())
                        .map(|worktree| worktree.key.clone())
                });
                if let Some(key) = key {
                    let endpoint_id = self.active_endpoint_id.clone();
                    self.toggle_collapsed_group(&endpoint_id, key);
                    self.persist_chrome_preferences(outcome);
                }
            }
            _ => {}
        }
    }

    fn activate_tab_context_action(
        &mut self,
        tab_id: String,
        workspace_id: String,
        action: ClientContextMenuAction,
        outcome: &mut ClientShellInput,
    ) {
        use crate::api::schema::{Method, TabTarget};

        self.push_endpoint_method(
            Method::TabFocus(TabTarget {
                tab_id: tab_id.clone(),
            }),
            outcome,
        );
        match action {
            ClientContextMenuAction::NewTab => {
                if self.config.prompt_new_tab_name {
                    let default_name = (self
                        .snapshot
                        .as_deref()
                        .map(|snapshot| {
                            snapshot
                                .tabs
                                .iter()
                                .filter(|tab| tab.workspace_id == workspace_id)
                                .count()
                        })
                        .unwrap_or(0)
                        + 1)
                    .to_string();
                    self.overlay = Some(ClientShellOverlay::Rename(ClientRenameOverlay {
                        title: "new tab",
                        input: TextEditor::new(&default_name, true),
                        target: ClientRenameTarget::NewTab {
                            workspace_id,
                            default_name,
                        },
                    }));
                } else {
                    self.push_endpoint_method(
                        Method::TabCreate(crate::api::schema::TabCreateParams {
                            workspace_id: Some(workspace_id),
                            cwd: None,
                            focus: true,
                            label: None,
                            env: Default::default(),
                        }),
                        outcome,
                    );
                }
            }
            ClientContextMenuAction::Rename => {
                let tab = self
                    .snapshot
                    .as_deref()
                    .and_then(|snapshot| snapshot.tabs.iter().find(|tab| tab.tab_id == tab_id));
                if let Some(tab) = tab {
                    self.overlay = Some(ClientShellOverlay::Rename(ClientRenameOverlay {
                        title: "rename tab",
                        input: TextEditor::new(&tab.label, false),
                        target: ClientRenameTarget::Tab {
                            tab_id,
                            auto_name: !tab.custom_label,
                            original_name: tab.label.clone(),
                        },
                    }));
                }
            }
            ClientContextMenuAction::Close => {
                self.request_tab_close(tab_id, outcome);
            }
            _ => {}
        }
    }

    fn activate_pane_context_action(
        &mut self,
        pane_id: String,
        workspace_id: String,
        source_pane_id: Option<String>,
        right_click_passthrough: bool,
        action: ClientContextMenuAction,
        outcome: &mut ClientShellInput,
    ) {
        use crate::api::schema::{
            Method, PaneInputSetParams, PaneRenameParams, PaneRightClickTarget, PaneSplitParams,
            PaneSwapParams, PaneTarget, PaneZoomMode, PaneZoomParams, SplitDirection,
        };

        match action {
            ClientContextMenuAction::RenamePane => {
                let label = self.snapshot.as_deref().and_then(|snapshot| {
                    snapshot
                        .panes
                        .iter()
                        .find(|pane| pane.pane_id == pane_id)
                        .and_then(|pane| pane.label.clone())
                });
                self.overlay = Some(ClientShellOverlay::Rename(ClientRenameOverlay {
                    title: "rename pane",
                    input: TextEditor::new(label.as_deref().unwrap_or_default(), label.is_none()),
                    target: ClientRenameTarget::Pane { pane_id },
                }));
            }
            ClientContextMenuAction::ClearPaneName => self.push_endpoint_method(
                Method::PaneRename(PaneRenameParams {
                    pane_id,
                    label: None,
                }),
                outcome,
            ),
            ClientContextMenuAction::SwapWithFocusedPane => {
                if let Some(source_pane_id) = source_pane_id {
                    self.push_endpoint_method(
                        Method::PaneSwap(PaneSwapParams {
                            pane_id: None,
                            direction: None,
                            source_pane_id: Some(source_pane_id.clone()),
                            target_pane_id: Some(pane_id),
                        }),
                        outcome,
                    );
                    self.push_endpoint_method(
                        Method::PaneFocus(PaneTarget {
                            pane_id: source_pane_id,
                        }),
                        outcome,
                    );
                }
            }
            ClientContextMenuAction::SplitRight | ClientContextMenuAction::SplitDown => {
                self.push_endpoint_method(
                    Method::PaneSplit(PaneSplitParams {
                        workspace_id: Some(workspace_id),
                        target_pane_id: Some(pane_id),
                        direction: if action == ClientContextMenuAction::SplitRight {
                            SplitDirection::Right
                        } else {
                            SplitDirection::Down
                        },
                        ratio: None,
                        cwd: None,
                        focus: true,
                        right_click: Default::default(),
                        env: Default::default(),
                    }),
                    outcome,
                );
            }
            ClientContextMenuAction::Zoom => self.push_endpoint_method(
                Method::PaneZoom(PaneZoomParams {
                    pane_id: Some(pane_id),
                    mode: PaneZoomMode::Toggle,
                }),
                outcome,
            ),
            ClientContextMenuAction::ToggleRightClickPassthrough => self.push_endpoint_method(
                Method::PaneInputSet(PaneInputSetParams {
                    pane_id,
                    right_click: if right_click_passthrough {
                        PaneRightClickTarget::Herdr
                    } else {
                        PaneRightClickTarget::Pane
                    },
                }),
                outcome,
            ),
            ClientContextMenuAction::TurnInit => {
                self.run_turn_init(pane_id, outcome);
            }
            ClientContextMenuAction::TurnSpawn => {
                self.open_start_turns_overlay(pane_id, ClientStartTurnsMode::Spawn);
                outcome.repaint = true;
            }
            ClientContextMenuAction::HubTurnStop => {
                self.run_turn_stop(pane_id, outcome);
            }
            ClientContextMenuAction::HubTurnRun => {
                self.open_start_turns_overlay(pane_id, ClientStartTurnsMode::LeaderHub);
                outcome.repaint = true;
            }
            ClientContextMenuAction::TeamStop => {
                self.run_team_stop(pane_id, outcome);
            }
            ClientContextMenuAction::PaneDialogStop => {
                self.run_turn_dialog_stop(pane_id, outcome);
            }
            ClientContextMenuAction::PaneDialog => {
                self.open_start_turns_overlay(pane_id, ClientStartTurnsMode::Dialog);
                outcome.repaint = true;
            }
            ClientContextMenuAction::TeamStart => {
                self.open_start_turns_overlay(pane_id, ClientStartTurnsMode::Team);
                outcome.repaint = true;
            }
            ClientContextMenuAction::ClosePane => self.request_pane_close(pane_id, outcome),
            _ => {}
        }
    }
}
