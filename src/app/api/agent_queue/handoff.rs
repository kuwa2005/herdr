//! Carries the agent input queue across a live handoff.
//!
//! The queue travels in the handoff manifest, over the private handoff socket.
//! A cold server restart takes it from disk instead (see `store`), in the same form.
//!
//! Three facts do not survive the replacement on their own and are handled here:
//! terminals get new ids (items are bound to the pane's new terminal when the old
//! binding still held at export), a restored agent can look idle before its screen
//! was read again (nothing is delivered for `IMPORT_HOLD`), and the new server has
//! not seen the user's unsent typing (panes with a draft are marked again).

use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use super::{NoticeTarget, PaneGate, QueuedItem};
use crate::api::schema::{QueuedInputInfo, QueuedInputState};
use crate::input_draft::KeyEffect;

/// Nothing is delivered for this long after an import, so agent states can be
/// detected again first.
pub(super) const IMPORT_HOLD: Duration = Duration::from_secs(10);
/// Largest total of queued text carried, as encoded JSON. The importing server
/// refuses manifests above 16 MiB, which would fail the whole handoff.
const MAX_CARRIED_TEXT_BYTES: usize = 2 * 1024 * 1024;

#[derive(Serialize, Deserialize)]
pub(super) struct CarriedTarget {
    pane_id: String,
    terminal_id: Option<String>,
    /// The pane still had this terminal at export: bind to its new terminal.
    current: bool,
    agent: Option<String>,
}

#[derive(Serialize, Deserialize)]
pub(super) struct CarriedItem {
    info: QueuedInputInfo,
    /// Absent when the text did not fit; the item then fails after the import.
    text: Option<String>,
    pub(super) remaining_ms: Option<u64>,
    target: CarriedTarget,
    notify: Option<CarriedTarget>,
    notice_lines: usize,
    /// The text was being typed and the outcome was not known yet. Never typed
    /// again; only saved queues contain these, a handoff settles them first.
    #[serde(default)]
    delivering: bool,
}

#[derive(Serialize, Deserialize)]
pub(super) struct CarriedGate {
    pane_id: String,
    elapsed_ms: u64,
    saw_work: bool,
}

#[derive(Default, Serialize, Deserialize)]
#[serde(default)]
pub(super) struct CarriedQueue {
    pub(super) items: Vec<CarriedItem>,
    finished: Vec<QueuedInputInfo>,
    pub(super) gates: Vec<CarriedGate>,
    pub(super) drafting: Vec<String>,
}

fn millis(duration: Duration) -> u64 {
    u64::try_from(duration.as_millis()).unwrap_or(u64::MAX)
}

impl crate::app::App {
    /// The queue as a manifest value. Leaves this server's queue usable, because
    /// the handoff can still be rolled back. Never types anything.
    pub(crate) fn export_agent_queue(&mut self) -> Option<serde_json::Value> {
        let now = Instant::now();
        // Items whose target already changed fail here, while the old ids still mean something.
        self.check_queue_targets(now);
        self.queue_failure_notices(now);

        let mut carried = self.waiting_agent_input(now, None, MAX_CARRIED_TEXT_BYTES);
        carried.gates = self
            .agent_queue
            .gates
            .iter()
            .map(|(pane_id, gate)| CarriedGate {
                pane_id: pane_id.clone(),
                elapsed_ms: millis(now.saturating_duration_since(gate.delivered_at)),
                saw_work: gate.saw_work,
            })
            .collect();
        for (ws_idx, workspace) in self.state.workspaces.iter().enumerate() {
            for pane in workspace.tabs.iter().flat_map(|tab| tab.panes.keys()) {
                let has_draft = self
                    .lookup_runtime_sender(ws_idx, *pane)
                    .is_some_and(|runtime| runtime.draft().is_drafting(self.state.draft_timeout));
                if has_draft {
                    carried.drafting.extend(self.public_pane_id(ws_idx, *pane));
                }
            }
        }
        carried.finished = self.agent_queue.finished.iter().cloned().collect();
        serde_json::to_value(carried)
            .map_err(|err| tracing::warn!(err = %err, "agent input queue not carried"))
            .ok()
    }

    /// The items that are not finished: being typed (without their text), then waiting.
    pub(super) fn waiting_agent_input(
        &self,
        now: Instant,
        delivering: Option<&QueuedItem>,
        max_text_bytes: usize,
    ) -> CarriedQueue {
        let carry_target =
            |pane_id: &str, terminal_id: Option<&str>, agent: Option<crate::detect::Agent>| {
                CarriedTarget {
                    pane_id: pane_id.to_owned(),
                    terminal_id: terminal_id.map(str::to_owned),
                    current: self
                        .queue_target_identity(pane_id)
                        .is_some_and(|(current, _)| terminal_id == Some(current.as_str())),
                    agent: agent.map(|agent| crate::detect::agent_label(agent).to_owned()),
                }
            };
        let carry_notify = |notify: &NoticeTarget| {
            carry_target(&notify.pane_id, Some(&notify.terminal_id), notify.agent)
        };
        let being_typed = |info: &QueuedInputInfo, notify: Option<&NoticeTarget>| CarriedItem {
            info: info.clone(),
            text: None,
            remaining_ms: None,
            target: carry_target(&info.pane_id, None, None),
            notify: notify.map(carry_notify),
            notice_lines: 0,
            delivering: true,
        };
        let mut items: Vec<CarriedItem> = self
            .agent_queue
            .inflight
            .iter()
            .map(|inflight| being_typed(&inflight.info, inflight.notify.as_ref()))
            .chain(delivering.map(|item| being_typed(&item.info, item.notify.as_ref())))
            .collect();
        let mut budget = max_text_bytes;
        items.extend(self.agent_queue.queued.iter().map(|item| {
            let encoded = serde_json::to_string(&item.text).map_or(usize::MAX, |s| s.len());
            let fits = encoded <= budget;
            if fits {
                budget -= encoded;
            }
            CarriedItem {
                info: item.info.clone(),
                text: fits.then(|| item.text.clone()),
                remaining_ms: item
                    .deadline
                    .map(|deadline| millis(deadline.saturating_duration_since(now))),
                target: carry_target(&item.info.pane_id, item.terminal_id.as_deref(), item.agent),
                notify: item.notify.as_ref().map(carry_notify),
                notice_lines: item.notice_lines,
                delivering: false,
            }
        }));
        CarriedQueue {
            items,
            ..Default::default()
        }
    }

    /// Takes over a queue exported by the replaced server. A value this version
    /// cannot read is dropped with a warning instead of failing the handoff.
    pub(crate) fn import_agent_queue(&mut self, value: serde_json::Value) {
        let carried: CarriedQueue = match serde_json::from_value(value) {
            Ok(carried) => carried,
            Err(err) => {
                tracing::warn!(err = %err, "agent input queue from the old server not readable; dropped");
                return;
            }
        };
        let queued = carried.items.len();
        self.take_over_agent_queue(carried, IMPORT_HOLD);
        if queued > 0 {
            tracing::info!(queued, "live handoff carried queued agent input");
        }
    }

    pub(super) fn take_over_agent_queue(&mut self, carried: CarriedQueue, hold: Duration) {
        let now = Instant::now();
        self.agent_queue.dirty = true;
        for pane_id in &carried.drafting {
            if let Some((ws_idx, pane)) = self.parse_pane_id(pane_id) {
                if let Some(runtime) = self.lookup_runtime_sender(ws_idx, pane) {
                    runtime.draft().note(KeyEffect::Edit);
                }
            }
        }
        for gate in carried.gates {
            // Without a usable past instant, wait the full settle time again.
            let delivered_at = now
                .checked_sub(Duration::from_millis(gate.elapsed_ms))
                .unwrap_or(now);
            self.agent_queue.gates.insert(
                gate.pane_id,
                PaneGate {
                    delivered_at,
                    saw_work: gate.saw_work,
                },
            );
        }
        self.agent_queue.finished.extend(carried.finished);
        for item in carried.items {
            let (terminal_id, agent) = self.rebind(&item.target);
            let notify = item.notify.as_ref().and_then(|target| {
                let (terminal_id, agent) = self.rebind(target);
                Some(NoticeTarget {
                    pane_id: target.pane_id.clone(),
                    terminal_id: terminal_id?,
                    agent,
                })
            });
            let Some(text) = item.text.filter(|_| !item.delivering) else {
                let reason = if item.delivering {
                    "delivery_unknown"
                } else {
                    "handoff_queue_too_large"
                };
                self.agent_queue.finish_undelivered(
                    item.info,
                    QueuedInputState::Failed,
                    Some(reason.into()),
                    notify,
                );
                continue;
            };
            self.agent_queue.queued.push_back(QueuedItem {
                info: item.info,
                text,
                deadline: item
                    .remaining_ms
                    .and_then(|ms| now.checked_add(Duration::from_millis(ms))),
                terminal_id,
                agent,
                missing_since: None,
                notify,
                notice_lines: item.notice_lines,
            });
        }
        self.agent_queue.hold_until = now.checked_add(hold);
    }

    fn rebind(&self, target: &CarriedTarget) -> (Option<String>, Option<crate::detect::Agent>) {
        let agent = target
            .agent
            .as_deref()
            .and_then(crate::detect::parse_agent_label);
        let terminal_id = if target.current {
            self.queue_target_identity(&target.pane_id)
                .map(|(terminal_id, _)| terminal_id)
                .or_else(|| target.terminal_id.clone())
        } else {
            target.terminal_id.clone()
        };
        (terminal_id, agent)
    }
}
