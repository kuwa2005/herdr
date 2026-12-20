use super::App;

impl App {
    pub(crate) fn find_pane(
        &self,
        pane_id: crate::layout::PaneId,
    ) -> Option<(usize, &crate::pane::PaneState)> {
        self.state
            .workspaces
            .iter()
            .enumerate()
            .find_map(|(ws_idx, ws)| ws.pane_state(pane_id).map(|pane| (ws_idx, pane)))
    }

    pub(crate) fn public_workspace_id(&self, ws_idx: usize) -> String {
        self.state.workspaces[ws_idx].id.clone()
    }

    pub(crate) fn public_tab_id(&self, ws_idx: usize, tab_idx: usize) -> Option<String> {
        let ws = self.state.workspaces.get(ws_idx)?;
        let tab_number = ws.public_tab_number(tab_idx)?;
        Some(crate::workspace::public_tab_id_for_number(
            &ws.id, tab_number,
        ))
    }

    pub(crate) fn public_pane_id(
        &self,
        ws_idx: usize,
        pane_id: crate::layout::PaneId,
    ) -> Option<String> {
        let ws = self.state.workspaces.get(ws_idx)?;
        let pane_number = ws.public_pane_number(pane_id)?;
        Some(crate::workspace::public_pane_id_for_number(
            &ws.id,
            pane_number,
        ))
    }

    pub(super) fn pane_launch_env(
        &self,
        ws_idx: usize,
        pane_id: crate::layout::PaneId,
        extra_env: Vec<(String, String)>,
    ) -> Option<crate::pane::PaneLaunchEnv> {
        let workspace_id = self.public_workspace_id(ws_idx);
        let ws = self.state.workspaces.get(ws_idx)?;
        let tab_idx = ws.find_tab_index_for_pane(pane_id)?;
        let tab_id = self.public_tab_id(ws_idx, tab_idx)?;
        let pane_id = self.public_pane_id(ws_idx, pane_id)?;
        Some(
            crate::pane::PaneLaunchEnv::from_extra(extra_env).with_identity(
                workspace_id,
                tab_id,
                pane_id,
            ),
        )
    }

    pub(crate) fn parse_workspace_id(&self, id: &str) -> Option<usize> {
        self.state
            .workspaces
            .iter()
            .position(|workspace| workspace.id == id)
            .or_else(|| id.strip_prefix("w_")?.parse::<usize>().ok()?.checked_sub(1))
            .or_else(|| id.parse::<usize>().ok()?.checked_sub(1))
            .filter(|&index| index < self.state.workspaces.len())
    }

    pub(crate) fn parse_tab_id(&self, id: &str) -> Option<(usize, usize)> {
        if let Some(rest) = id.strip_prefix("t_") {
            let (ws_raw, tab_raw) = rest.rsplit_once('_')?;
            let ws_idx = self.parse_workspace_id(ws_raw)?;
            let tab_idx = tab_raw.parse::<usize>().ok()?.checked_sub(1)?;
            self.state.workspaces.get(ws_idx)?.tabs.get(tab_idx)?;
            return Some((ws_idx, tab_idx));
        }

        let (ws_raw, tab_raw) = id.rsplit_once(':')?;
        let ws_idx = self.parse_workspace_id(ws_raw)?;
        let tab_idx = if let Some(encoded) = tab_raw.strip_prefix('t') {
            let tab_number = crate::workspace::decode_public_number(encoded)?;
            self.state
                .workspaces
                .get(ws_idx)?
                .tabs
                .iter()
                .position(|tab| tab.number == tab_number)?
        } else {
            tab_raw.parse::<usize>().ok()?.checked_sub(1)?
        };
        self.state.workspaces.get(ws_idx)?.tabs.get(tab_idx)?;
        Some((ws_idx, tab_idx))
    }

    fn resolve_raw_pane_id(&self, raw: u32) -> Option<crate::layout::PaneId> {
        if let Some(alias) = self.state.pane_id_aliases.get(&raw).copied() {
            return self.find_pane(alias).map(|_| alias);
        }
        let pane_id = crate::layout::PaneId::from_raw(raw);
        if self.find_pane(pane_id).is_some() {
            return Some(pane_id);
        }
        None
    }

    /// Resolve a pane by public ID, or — when the string is not shaped like a
    /// pane ID — by an exact, unique manual pane label (`pane rename`).
    pub(crate) fn parse_pane_id(&self, id: &str) -> Option<(usize, crate::layout::PaneId)> {
        self.parse_pane_id_exact(id).or_else(|| {
            if looks_like_pane_id(id) {
                return None;
            }
            match self.panes_with_label(id).as_slice() {
                [only] => Some(*only),
                _ => None,
            }
        })
    }

    /// Every live pane whose manual label equals `label` exactly.
    pub(crate) fn panes_with_label(&self, label: &str) -> Vec<(usize, crate::layout::PaneId)> {
        if label.is_empty() {
            return Vec::new();
        }
        let mut out = Vec::new();
        for (ws_idx, ws) in self.state.workspaces.iter().enumerate() {
            for tab in &ws.tabs {
                for pane_id in tab.layout.pane_ids() {
                    let matches = tab
                        .terminal_id(pane_id)
                        .and_then(|terminal_id| self.state.terminals.get(terminal_id))
                        .is_some_and(|terminal| terminal.manual_label.as_deref() == Some(label));
                    if matches {
                        out.push((ws_idx, pane_id));
                    }
                }
            }
        }
        out
    }

    /// Give every tab pane without a manual label a default one
    /// (`pane-1`, `pane-2`, …), unique across the server, so any pane can be
    /// addressed by name. Returns true when a label was assigned.
    ///
    /// A pane that is the only pane of an auto-named tab (a newly opened tab
    /// or workspace) also names its tab after the label, so the number shows
    /// even though an unsplit pane draws no pane header. The tab name is only
    /// an initial value: later renames of either are independent.
    pub(crate) fn assign_default_pane_labels(&mut self) -> bool {
        let mut unlabeled = Vec::new();
        let mut used = std::collections::HashSet::new();
        for (ws_idx, ws) in self.state.workspaces.iter().enumerate() {
            for (tab_idx, tab) in ws.tabs.iter().enumerate() {
                let pane_ids = tab.layout.pane_ids();
                let names_tab = pane_ids.len() == 1 && tab.is_auto_named();
                for pane_id in pane_ids {
                    let Some(terminal_id) = tab.terminal_id(pane_id) else {
                        continue;
                    };
                    let Some(terminal) = self.state.terminals.get(terminal_id) else {
                        continue;
                    };
                    match terminal.manual_label.as_deref() {
                        Some(label) => {
                            used.insert(label.to_string());
                        }
                        None => unlabeled
                            .push((terminal_id.clone(), names_tab.then_some((ws_idx, tab_idx)))),
                    }
                }
            }
        }
        if unlabeled.is_empty() {
            return false;
        }
        let mut next = 1usize;
        for (terminal_id, tab_to_name) in unlabeled {
            let label = loop {
                let candidate = format!("{DEFAULT_PANE_LABEL_PREFIX}{next}");
                next += 1;
                if !used.contains(&candidate) {
                    break candidate;
                }
            };
            if let Some(terminal) = self.state.terminals.get_mut(&terminal_id) {
                used.insert(label.clone());
                terminal.set_manual_label(label.clone());
                if let Some((ws_idx, tab_idx)) = tab_to_name {
                    if let Some(tab) = self
                        .state
                        .workspaces
                        .get_mut(ws_idx)
                        .and_then(|ws| ws.tabs.get_mut(tab_idx))
                    {
                        tab.set_custom_name(label);
                    }
                }
            }
        }
        self.state.mark_session_dirty();
        true
    }

    fn parse_pane_id_exact(&self, id: &str) -> Option<(usize, crate::layout::PaneId)> {
        if let Some(alias) = self.state.public_pane_id_aliases.get(id).copied() {
            return self.find_pane(alias).map(|(ws_idx, _)| (ws_idx, alias));
        }

        if let Some(rest) = id.strip_prefix("p_") {
            if let Some((ws_raw, pane_raw)) = rest.rsplit_once('_') {
                let ws_idx = self.parse_workspace_id(ws_raw)?;
                let pane_id = self.resolve_raw_pane_id(pane_raw.parse::<u32>().ok()?)?;
                self.state.workspaces.get(ws_idx)?.pane_state(pane_id)?;
                return Some((ws_idx, pane_id));
            }

            let pane_id = self.resolve_raw_pane_id(rest.parse::<u32>().ok()?)?;
            return self.find_pane(pane_id).map(|(ws_idx, _)| (ws_idx, pane_id));
        }

        if let Some((ws_raw, pane_number_raw)) = id.rsplit_once(":p") {
            let ws_idx = self.parse_workspace_id(ws_raw)?;
            let pane_number = crate::workspace::decode_public_number(pane_number_raw)?;
            let ws = self.state.workspaces.get(ws_idx)?;
            let pane_id = ws
                .public_pane_numbers
                .iter()
                .find_map(|(pane_id, number)| (*number == pane_number).then_some(*pane_id))?;
            return Some((ws_idx, pane_id));
        }

        let (ws_raw, pane_number_raw) = id.rsplit_once('-')?;
        let ws_idx = self.parse_workspace_id(ws_raw)?;
        let pane_number = pane_number_raw.parse::<usize>().ok()?;
        let ws = self.state.workspaces.get(ws_idx)?;
        let pane_id = ws
            .public_pane_numbers
            .iter()
            .find_map(|(pane_id, number)| (*number == pane_number).then_some(*pane_id))?;
        Some((ws_idx, pane_id))
    }

    pub(crate) fn parse_current_public_pane_id(
        &self,
        id: &str,
    ) -> Option<(usize, crate::layout::PaneId)> {
        let (ws_idx, pane_id) = self.parse_pane_id(id)?;
        (self.public_pane_id(ws_idx, pane_id).as_deref() == Some(id)).then_some((ws_idx, pane_id))
    }
}

pub(crate) const DEFAULT_PANE_LABEL_PREFIX: &str = "pane-";

/// True when `id` uses one of the public pane-ID shapes (`p_…`, `<ws>:p<n>`).
/// Such strings never fall back to label lookup, so a stale ID cannot be
/// silently redirected to a pane that happens to carry that text as a label.
fn looks_like_pane_id(id: &str) -> bool {
    if id.starts_with("p_") {
        return true;
    }
    id.rsplit_once(":p").is_some_and(|(ws, number)| {
        !ws.is_empty() && !number.is_empty() && number.chars().all(|c| c.is_ascii_alphanumeric())
    })
}

#[cfg(test)]
mod tests {
    use super::App;
    use crate::{config::Config, workspace::Workspace};

    #[test]
    fn numeric_workspace_ids_beyond_the_last_workspace_are_not_found() {
        let (_api_tx, api_rx) = tokio::sync::mpsc::unbounded_channel();
        let mut app = App::new(
            &Config::default(),
            crate::app::AppPolicy::TEST,
            None,
            api_rx,
            crate::api::EventHub::default(),
        );
        app.state.workspaces = vec![Workspace::test_new("only")];
        let id = app.state.workspaces[0].id.clone();

        assert_eq!(app.parse_workspace_id(&id), Some(0));
        assert_eq!(app.parse_workspace_id("1"), Some(0));
        assert_eq!(app.parse_workspace_id("w_1"), Some(0));
        for id in ["2", "999", "w_2", "w_999", "0", "w_0"] {
            assert_eq!(app.parse_workspace_id(id), None, "{id}");
        }
        assert_eq!(app.parse_tab_id("2:1"), None);
    }
}
