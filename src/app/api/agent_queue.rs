//! Per-pane queue of agent input (`agent.enqueue`, `agent.queue`, `agent.dequeue`).
//!
//! Senders hand the server a prompt and return at once. The server types it and
//! presses Enter only when the target agent is idle or done, not blocked, ready,
//! and the user is not midway through typing in that pane (`crate::input_draft`).
//! Items for one pane go out in order, one turn at a time: after a delivery the
//! next item waits until the agent has been seen working and is idle again, or
//! until `SETTLE_WITHOUT_WORK` passes without any work (commands such as `/clear`
//! never show a working state). While that gate is closed, `agent prompt
//! --require-idle` from other senders is refused too (`agent_settling`).
//!
//! An item is bound to the terminal and agent kind it was queued for. If the
//! pane's terminal or agent kind changes, the item fails (`agent_changed`);
//! if the pane or agent stays gone for `GONE_GRACE`, it fails (`pane_gone` /
//! `agent_gone`).
//!
//! With `notify_failure`, an item that expires or fails queues a short notice for
//! that agent (usually the sender). Notices waiting for one pane are merged into a
//! single item, are never sent to a pane whose terminal or agent kind changed since,
//! and never produce notices themselves. A cancelled item produces none.
//!
//! The text is not echoed in responses or written to herdr's tracing log. Like
//! `agent prompt`, a delivered text is recorded in the session journal when that
//! is enabled. A live handoff carries the queue to the new server (see `handoff`),
//! and a saved copy brings it back after a crash or restart (see `store`; not on
//! Windows). Item ids carry a per-server-start token, so an id from before a
//! restart is never confused with a new item.

#[cfg(unix)]
mod handoff;
#[cfg(unix)]
mod store;

use std::collections::{HashMap, VecDeque};
use std::sync::mpsc::{Receiver, TryRecvError};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use super::responses::{encode_error, encode_success};
use crate::api::schema::{
    AgentDequeueParams, AgentEnqueueParams, AgentPromptParams, AgentQueueParams, QueuedInputInfo,
    QueuedInputState, ResponseResult,
};

/// Items waiting per pane before `agent.enqueue` refuses with `queue_full`.
pub(crate) const MAX_QUEUED_PER_PANE: usize = 32;
/// Largest accepted text, in bytes.
pub(crate) const MAX_QUEUED_TEXT_BYTES: usize = 256 * 1024;
/// Finished items kept for `agent.queue`.
const MAX_FINISHED: usize = 256;
/// After a delivery that never showed work, release the pane after this long.
pub(crate) const SETTLE_WITHOUT_WORK: Duration = Duration::from_secs(20);
/// Minimum spacing between queue pumps driven by the server loop.
const PUMP_INTERVAL: Duration = Duration::from_millis(100);
/// Longest accepted ttl (7 days).
pub(crate) const MAX_TTL_SECS: u64 = 7 * 24 * 60 * 60;
/// How long a pane or agent may be missing before its items fail.
pub(crate) const GONE_GRACE: Duration = Duration::from_secs(60);

/// A token that differs between server starts, so ids never repeat across a restart.
fn boot_token() -> &'static str {
    static TOKEN: std::sync::OnceLock<String> = std::sync::OnceLock::new();
    TOKEN.get_or_init(|| format!("{:x}", unix_ms() ^ ((std::process::id() as u64) << 40)))
}

/// How long a failure notice waits for its reader.
const NOTICE_TTL: Duration = Duration::from_secs(24 * 60 * 60);
/// Failures listed one by one in a notice; the rest are only counted.
const MAX_NOTICE_LINES: usize = 20;
/// The reader can be a new conversation in the same pane, so say what to do then.
const NOTICE_HEADER: &str = "[herdr] messages queued from this pane were not confirmed as \
delivered (ignore this if an earlier conversation sent them):";

/// Who to tell when an item is not delivered, as they were when it was queued.
#[derive(Clone)]
struct NoticeTarget {
    pane_id: String,
    terminal_id: String,
    agent: Option<crate::detect::Agent>,
}

struct QueuedItem {
    info: QueuedInputInfo,
    text: String,
    deadline: Option<Instant>,
    /// The terminal and agent kind the item was queued for.
    terminal_id: Option<String>,
    agent: Option<crate::detect::Agent>,
    /// Since when the pane or its agent has been missing.
    missing_since: Option<Instant>,
    notify: Option<NoticeTarget>,
    /// How many failures this item reports when it is itself a notice, else 0.
    notice_lines: usize,
}

struct Inflight {
    info: QueuedInputInfo,
    completion: Receiver<std::io::Result<()>>,
    notify: Option<NoticeTarget>,
}

#[derive(Clone, Copy)]
struct PaneGate {
    delivered_at: Instant,
    saw_work: bool,
}

#[derive(Default)]
pub(crate) struct AgentInputQueue {
    next_id: u64,
    queued: VecDeque<QueuedItem>,
    inflight: Vec<Inflight>,
    finished: VecDeque<QueuedInputInfo>,
    gates: HashMap<String, PaneGate>,
    /// Failure notices not queued yet.
    notices: Vec<(NoticeTarget, String)>,
    last_pump: Option<Instant>,
    /// Nothing is delivered before this instant (set after a handoff or restart).
    hold_until: Option<Instant>,
    /// Missing agents are waited for until this instant (set after a restart).
    gone_grace_until: Option<Instant>,
    /// The waiting items changed since they were last saved.
    dirty: bool,
    #[cfg(unix)]
    store: Option<store::QueueStore>,
}

fn unix_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

impl AgentInputQueue {
    pub(crate) fn is_idle(&self) -> bool {
        self.queued.is_empty() && self.inflight.is_empty()
    }

    fn finish(
        &mut self,
        mut info: QueuedInputInfo,
        state: QueuedInputState,
        error: Option<String>,
    ) {
        info.state = state;
        info.position = None;
        info.waiting_reason = None;
        info.finished_unix_ms = Some(unix_ms());
        info.error = error;
        self.dirty = true;
        self.finished.push_back(info);
        while self.finished.len() > MAX_FINISHED {
            self.finished.pop_front();
        }
    }

    /// Finishes an item that did not arrive and records the notice for its sender.
    fn finish_undelivered(
        &mut self,
        info: QueuedInputInfo,
        state: QueuedInputState,
        error: Option<String>,
        notify: Option<NoticeTarget>,
    ) {
        if let Some(target) = notify {
            let outcome = match (state, error.as_deref()) {
                (QueuedInputState::Expired, _) => "expired, not delivered".to_owned(),
                (_, reason) => format!("failed ({})", reason.unwrap_or("unknown")),
            };
            let minutes = unix_ms().saturating_sub(info.enqueued_unix_ms) / 60_000;
            let line = format!(
                "{} to {}, queued {minutes} min ago: {outcome}",
                info.id, info.pane_id
            );
            self.notices.push((target, line));
        }
        self.finish(info, state, error);
    }

    /// The agent in `pane_id` started working: release its one-turn gate once idle.
    pub(crate) fn note_agent_working(&mut self, pane_id: &str) {
        if let Some(gate) = self.gates.get_mut(pane_id) {
            gate.saw_work = true;
        }
    }

    fn new_item_id(&mut self) -> String {
        self.next_id += 1;
        format!("q-{}-{}", boot_token(), self.next_id)
    }

    fn queued_count(&self, pane_id: &str) -> usize {
        self.queued
            .iter()
            .filter(|item| item.info.pane_id == pane_id)
            .count()
    }

    /// Items currently being typed (text sent, Enter pending).
    pub(crate) fn inflight_count(&self) -> usize {
        self.inflight.len()
    }

    pub(crate) fn queued_total(&self) -> usize {
        self.queued.len()
    }

    pub(crate) fn gate_open(&self, pane_id: &str, now: Instant) -> bool {
        if self.inflight.iter().any(|f| f.info.pane_id == pane_id) {
            return false;
        }
        match self.gates.get(pane_id) {
            None => true,
            Some(gate) => {
                gate.saw_work || now.duration_since(gate.delivered_at) >= SETTLE_WITHOUT_WORK
            }
        }
    }
}

fn waiting_reason_from_code(code: Option<&str>) -> String {
    match code {
        Some("agent_blocked") => "agent_blocked".into(),
        Some("agent_not_idle") => "agent_working".into(),
        Some("agent_user_drafting") => "user_drafting".into(),
        Some("agent_settling") => "settling".into(),
        Some(other) => other.into(),
        None => "unknown".into(),
    }
}

impl crate::app::App {
    fn prompt_params(pane_id: &str, text: &str) -> AgentPromptParams {
        AgentPromptParams {
            target: pane_id.to_owned(),
            text: text.to_owned(),
            wait: None,
            require_idle: true,
        }
    }

    /// Why the next item for `pane_id` cannot go out now, or `None` when it can.
    fn queue_waiting_reason(&self, pane_id: &str, now: Instant) -> Option<String> {
        let held = self.agent_queue.hold_until.is_some_and(|until| now < until);
        if held || !self.agent_queue.gate_open(pane_id, now) {
            return Some("settling".into());
        }
        let probe = Self::prompt_params(pane_id, " ");
        match self.validate_agent_prompt(String::new(), &probe) {
            Ok(_) => None,
            Err(response) => Some(waiting_reason_from_code(
                super::agents::error_code_of(&response).as_deref(),
            )),
        }
    }

    fn describe_queued(&self, now: Instant) -> Vec<QueuedInputInfo> {
        let mut positions: HashMap<&str, usize> = HashMap::new();
        let mut reasons: HashMap<String, Option<String>> = HashMap::new();
        let mut out = Vec::new();
        for item in &self.agent_queue.queued {
            let pane = item.info.pane_id.as_str();
            let position = positions.entry(pane).or_insert(0);
            *position += 1;
            let mut info = item.info.clone();
            info.position = Some(*position);
            let reason = reasons
                .entry(pane.to_owned())
                .or_insert_with(|| self.queue_waiting_reason(pane, now))
                .clone();
            info.waiting_reason = if *position == 1 {
                reason.or_else(|| Some("ready".into()))
            } else {
                Some("behind_earlier_items".into())
            };
            out.push(info);
        }
        out
    }

    pub(super) fn handle_agent_enqueue(
        &mut self,
        id: String,
        params: AgentEnqueueParams,
    ) -> String {
        if params.text.is_empty() {
            return encode_error(id, "empty_agent_prompt", "queued input must not be empty");
        }
        if params.text.len() > MAX_QUEUED_TEXT_BYTES {
            return encode_error(
                id,
                "queued_input_too_large",
                format!("queued input is limited to {MAX_QUEUED_TEXT_BYTES} bytes"),
            );
        }
        let resolved = match self.resolve_agent_target(&params.target) {
            Ok(resolved) => resolved,
            Err(err) => {
                return super::responses::encode_error_body(id, self.agent_target_error_body(err))
            }
        };
        let Some(pane_id) = self.public_pane_id(resolved.ws_idx, resolved.pane_id) else {
            return encode_error(
                id,
                "agent_not_found",
                format!("agent {} not found", params.target),
            );
        };
        if params.ttl_secs.is_some_and(|secs| secs > MAX_TTL_SECS) {
            return encode_error(
                id,
                "invalid_ttl",
                format!("ttl is limited to {MAX_TTL_SECS} seconds"),
            );
        }
        if self.agent_queue.queued_count(&pane_id) >= MAX_QUEUED_PER_PANE {
            return encode_error(
                id,
                "queue_full",
                format!("{pane_id} already has {MAX_QUEUED_PER_PANE} queued items"),
            );
        }
        let notify = match params.notify_failure.as_deref() {
            None => None,
            Some(target) => match self.notice_target(target) {
                Some(notify) => Some(notify),
                None => {
                    return encode_error(
                        id,
                        "notify_target_not_found",
                        format!("agent {target} not found; nothing was queued"),
                    )
                }
            },
        };
        let item_id = self.agent_queue.new_item_id();
        let (terminal_id, agent) = self.queue_target_identity(&pane_id).unzip();
        let agent = agent.flatten();
        let info = QueuedInputInfo {
            id: item_id.clone(),
            target: params.target.clone(),
            pane_id: pane_id.clone(),
            state: QueuedInputState::Queued,
            chars: params.text.chars().count(),
            position: None,
            waiting_reason: None,
            enqueued_unix_ms: unix_ms(),
            finished_unix_ms: None,
            error: None,
        };
        crate::logging::api_input_target(&crate::logging::InputRoute {
            request_id: &id,
            method: "agent.enqueue",
            input_target: &params.target,
            pane_id: Some(pane_id.as_str()),
            text_chars: info.chars,
            key_count: 0,
            stage: "enqueued",
            error_code: None,
        });
        self.agent_queue.queued.push_back(QueuedItem {
            info,
            text: params.text,
            deadline: params
                .ttl_secs
                .and_then(|secs| Instant::now().checked_add(Duration::from_secs(secs))),
            terminal_id,
            agent,
            missing_since: None,
            notify,
            notice_lines: 0,
        });
        self.agent_queue.dirty = true;
        // Deliver at once when the pane is ready, so an idle agent is not kept waiting.
        self.pump_agent_queue_now();
        let item = self
            .find_queue_item(&item_id, Instant::now())
            .expect("an item just enqueued is queued, inflight or finished");
        encode_success(id, ResponseResult::AgentEnqueued { item })
    }

    fn find_queue_item(&self, item_id: &str, now: Instant) -> Option<QueuedInputInfo> {
        if let Some(info) = self
            .describe_queued(now)
            .into_iter()
            .find(|i| i.id == item_id)
        {
            return Some(info);
        }
        if let Some(f) = self
            .agent_queue
            .inflight
            .iter()
            .find(|f| f.info.id == item_id)
        {
            return Some(f.info.clone());
        }
        self.agent_queue
            .finished
            .iter()
            .rev()
            .find(|i| i.id == item_id)
            .cloned()
    }

    fn notice_target(&self, target: &str) -> Option<NoticeTarget> {
        // A moved pane keeps its old id in the agent's environment: accept that alias.
        let current = self
            .parse_pane_id(target)
            .and_then(|(ws_idx, pane)| self.public_pane_id(ws_idx, pane));
        let resolved = self
            .resolve_agent_target(current.as_deref().unwrap_or(target))
            .ok()?;
        let pane_id = self.public_pane_id(resolved.ws_idx, resolved.pane_id)?;
        let (terminal_id, agent) = self.queue_target_identity(&pane_id)?;
        Some(NoticeTarget {
            pane_id,
            terminal_id,
            agent,
        })
    }

    /// Turns recorded failures into queued notices, one waiting item per reader.
    fn queue_failure_notices(&mut self, now: Instant) {
        for (target, line) in std::mem::take(&mut self.agent_queue.notices) {
            let same_reader =
                self.queue_target_identity(&target.pane_id)
                    .is_some_and(|(terminal_id, agent)| {
                        terminal_id == target.terminal_id
                            && (agent.is_none() || target.agent.is_none() || agent == target.agent)
                    });
            if !same_reader {
                tracing::info!(pane_id = %target.pane_id, "queue failure notice dropped: reader changed");
                continue;
            }
            self.agent_queue.dirty = true;
            if let Some(waiting) = self
                .agent_queue
                .queued
                .iter_mut()
                .find(|item| item.notice_lines > 0 && item.info.pane_id == target.pane_id)
            {
                waiting.notice_lines += 1;
                let hidden = waiting.notice_lines.saturating_sub(MAX_NOTICE_LINES);
                if hidden > 1 {
                    // Replace the previous count.
                    let end = waiting.text.rfind('\n').unwrap_or(waiting.text.len());
                    waiting.text.truncate(end);
                }
                waiting.text.push('\n');
                if hidden > 0 {
                    waiting.text.push_str(&format!("and {hidden} more"));
                } else {
                    waiting.text.push_str(&line);
                }
                waiting.deadline = now.checked_add(NOTICE_TTL);
                waiting.info.chars = waiting.text.chars().count();
                continue;
            }
            let text = format!("{NOTICE_HEADER}\n{line}");
            let info = QueuedInputInfo {
                id: self.agent_queue.new_item_id(),
                target: target.pane_id.clone(),
                pane_id: target.pane_id,
                state: QueuedInputState::Queued,
                chars: text.chars().count(),
                position: None,
                waiting_reason: None,
                enqueued_unix_ms: unix_ms(),
                finished_unix_ms: None,
                error: None,
            };
            self.agent_queue.queued.push_back(QueuedItem {
                info,
                text,
                deadline: now.checked_add(NOTICE_TTL),
                terminal_id: Some(target.terminal_id),
                agent: target.agent,
                missing_since: None,
                notify: None,
                notice_lines: 1,
            });
        }
    }

    /// The terminal id and known agent kind currently in `pane_id`.
    fn queue_target_identity(
        &self,
        pane_id: &str,
    ) -> Option<(String, Option<crate::detect::Agent>)> {
        let (ws_idx, pane) = self.parse_pane_id(pane_id)?;
        let terminal_id = self
            .state
            .workspaces
            .get(ws_idx)?
            .terminal_id(pane)?
            .clone();
        let agent = self
            .state
            .terminals
            .get(&terminal_id)
            .and_then(|terminal| terminal.effective_known_agent());
        Some((terminal_id.to_string(), agent))
    }

    /// Fails items whose pane or agent changed or stayed gone.
    fn check_queue_targets(&mut self, now: Instant) {
        let mut kept = VecDeque::new();
        for mut item in std::mem::take(&mut self.agent_queue.queued) {
            let current = self.queue_target_identity(&item.info.pane_id);
            let failure = match &current {
                Some((terminal_id, _))
                    if item
                        .terminal_id
                        .as_deref()
                        .is_some_and(|t| t != terminal_id) =>
                {
                    Some("agent_changed")
                }
                Some((_, Some(agent))) if item.agent.is_some_and(|a| a != *agent) => {
                    Some("agent_changed")
                }
                Some((_, now_agent)) if item.agent.is_none() || now_agent.is_some() => {
                    item.missing_since = None;
                    None
                }
                missing => {
                    let since = *item.missing_since.get_or_insert(now);
                    let waited = now.duration_since(since) >= GONE_GRACE
                        && self
                            .agent_queue
                            .gone_grace_until
                            .is_none_or(|until| now >= until);
                    waited.then_some(if missing.is_none() {
                        "pane_gone"
                    } else {
                        "agent_gone"
                    })
                }
            };
            match failure {
                Some(code) => {
                    self.agent_queue.finish_undelivered(
                        item.info,
                        QueuedInputState::Failed,
                        Some(code.into()),
                        item.notify,
                    );
                }
                None => kept.push_back(item),
            }
        }
        self.agent_queue.queued = kept;
    }

    pub(super) fn handle_agent_queue(&mut self, id: String, params: AgentQueueParams) -> String {
        self.pump_agent_queue_now();
        let now = Instant::now();
        let pane_filter = match &params.target {
            None => None,
            Some(target) => match self.resolve_agent_target(target) {
                Ok(resolved) => self.public_pane_id(resolved.ws_idx, resolved.pane_id),
                // A closed pane can still have finished items under its old id.
                Err(_) => Some(target.clone()),
            },
        };
        let mut items = self.describe_queued(now);
        items.extend(self.agent_queue.inflight.iter().map(|f| f.info.clone()));
        items.extend(self.agent_queue.finished.iter().rev().cloned());
        items.retain(|item| {
            pane_filter
                .as_ref()
                .is_none_or(|pane| &item.pane_id == pane)
                && params.id.as_ref().is_none_or(|wanted| &item.id == wanted)
        });
        encode_success(id, ResponseResult::AgentQueue { items })
    }

    pub(super) fn handle_agent_dequeue(
        &mut self,
        id: String,
        params: AgentDequeueParams,
    ) -> String {
        let Some(index) = self
            .agent_queue
            .queued
            .iter()
            .position(|item| item.info.id == params.id)
        else {
            let code = if self.find_queue_item(&params.id, Instant::now()).is_some() {
                "queue_item_not_queued"
            } else {
                "queue_item_not_found"
            };
            return encode_error(
                id,
                code,
                format!("{} is not waiting in the queue", params.id),
            );
        };
        let item = self
            .agent_queue
            .queued
            .remove(index)
            .expect("index from position");
        self.agent_queue
            .finish(item.info.clone(), QueuedInputState::Cancelled, None);
        let item = self
            .agent_queue
            .finished
            .back()
            .cloned()
            .expect("just finished");
        self.save_agent_queue(None);
        encode_success(id, ResponseResult::AgentDequeued { item })
    }

    /// Called from the server loop. Cheap when the queue is empty.
    pub(crate) fn pump_agent_queue(&mut self) {
        if self.agent_queue.is_idle()
            && self.agent_queue.notices.is_empty()
            && !self.agent_queue.dirty
        {
            return;
        }
        let now = Instant::now();
        if self
            .agent_queue
            .last_pump
            .is_some_and(|last| now.duration_since(last) < PUMP_INTERVAL)
        {
            return;
        }
        self.pump_agent_queue_now();
    }

    pub(crate) fn pump_agent_queue_now(&mut self) {
        let now = Instant::now();
        self.agent_queue.last_pump = Some(now);
        self.settle_agent_queue_inflight();
        self.deliver_agent_queue(now);
        self.queue_failure_notices(now);
        #[cfg(unix)]
        if !self.agent_queue.is_idle()
            && self
                .agent_queue
                .store
                .as_ref()
                .is_some_and(|store| !store.is_fresh(now))
        {
            self.agent_queue.dirty = true;
        }
        self.save_agent_queue(None);
    }

    /// Queued input is not saved on this platform.
    #[cfg(not(unix))]
    fn save_agent_queue(&mut self, _delivering: Option<&QueuedItem>) -> bool {
        self.agent_queue.dirty = false;
        true
    }

    #[cfg(not(unix))]
    pub(crate) fn configure_agent_queue_store(&mut self, _enabled: bool) {}

    #[cfg(not(unix))]
    pub(crate) fn restore_agent_queue(&mut self) {}

    /// Records the outcome of submissions whose delayed Enter has gone out.
    /// Never types anything (safe while a live handoff is starting).
    pub(crate) fn settle_agent_queue_inflight(&mut self) {
        // 1. Settle finished submissions.
        let mut still = Vec::new();
        for inflight in std::mem::take(&mut self.agent_queue.inflight) {
            match inflight.completion.try_recv() {
                Err(TryRecvError::Empty) => still.push(inflight),
                Ok(Ok(())) => {
                    crate::logging::api_input_completed(
                        &inflight.info.id,
                        "agent.enqueue",
                        &inflight.info.pane_id,
                        "completed",
                    );
                    self.agent_queue
                        .finish(inflight.info, QueuedInputState::Delivered, None);
                }
                Ok(Err(err)) => {
                    self.agent_queue.finish_undelivered(
                        inflight.info,
                        QueuedInputState::Failed,
                        Some(err.to_string()),
                        inflight.notify,
                    );
                }
                Err(TryRecvError::Disconnected) => {
                    self.agent_queue.finish_undelivered(
                        inflight.info,
                        QueuedInputState::Failed,
                        Some("pty actor closed".into()),
                        inflight.notify,
                    );
                }
            }
        }
        self.agent_queue.inflight = still;
    }

    fn deliver_agent_queue(&mut self, now: Instant) {
        // 2. Expire items past their ttl.
        let mut kept = VecDeque::new();
        for item in std::mem::take(&mut self.agent_queue.queued) {
            if item.deadline.is_some_and(|deadline| now >= deadline) {
                self.agent_queue.finish_undelivered(
                    item.info,
                    QueuedInputState::Expired,
                    None,
                    item.notify,
                );
            } else {
                kept.push_back(item);
            }
        }
        self.agent_queue.queued = kept;

        // 3. Fail items whose target changed or is gone; forget idle gates.
        self.check_queue_targets(now);
        let busy: std::collections::HashSet<String> = self
            .agent_queue
            .queued
            .iter()
            .map(|item| item.info.pane_id.clone())
            .chain(
                self.agent_queue
                    .inflight
                    .iter()
                    .map(|f| f.info.pane_id.clone()),
            )
            .collect();
        self.agent_queue.gates.retain(|pane, gate| {
            busy.contains(pane)
                || !(gate.saw_work || now.duration_since(gate.delivered_at) >= SETTLE_WITHOUT_WORK)
        });

        // 4. Deliver the first item of each pane whose agent is ready.
        let mut seen = std::collections::HashSet::new();
        let mut index = 0;
        while index < self.agent_queue.queued.len() {
            let pane_id = self.agent_queue.queued[index].info.pane_id.clone();
            if !seen.insert(pane_id.clone()) {
                index += 1;
                continue;
            }
            if self.queue_waiting_reason(&pane_id, now).is_some() {
                index += 1;
                continue;
            }
            let item = self
                .agent_queue
                .queued
                .remove(index)
                .expect("index within queue");
            let params = Self::prompt_params(&pane_id, &item.text);
            let validated = match self.validate_agent_prompt(item.info.id.clone(), &params) {
                Ok(validated) => validated,
                Err(_) => {
                    // The state changed between the check and now; try again later.
                    self.agent_queue.queued.insert(index, item);
                    index += 1;
                    continue;
                }
            };
            if !self.save_agent_queue(Some(&item)) {
                self.agent_queue.queued.insert(index, item);
                index += 1;
                continue;
            }
            match self.submit_agent_prompt(validated, &params) {
                Ok((_, _, completion)) => {
                    crate::logging::api_input_target(&crate::logging::InputRoute {
                        request_id: &item.info.id,
                        method: "agent.enqueue",
                        input_target: &item.info.target,
                        pane_id: Some(pane_id.as_str()),
                        text_chars: item.info.chars,
                        key_count: 0,
                        stage: "queued",
                        error_code: None,
                    });
                    crate::session_journal::record_instruction(
                        self.state.session_journal,
                        &item.info.target,
                        Some(pane_id.as_str()),
                        &item.text,
                    );
                    self.agent_queue.gates.insert(
                        pane_id,
                        PaneGate {
                            delivered_at: now,
                            saw_work: false,
                        },
                    );
                    let mut info = item.info;
                    info.state = QueuedInputState::Delivering;
                    info.position = None;
                    info.waiting_reason = None;
                    self.agent_queue.inflight.push(Inflight {
                        info,
                        completion,
                        notify: item.notify,
                    });
                }
                Err(response) => {
                    let code = super::agents::error_code_of(&response);
                    self.agent_queue.finish_undelivered(
                        item.info,
                        QueuedInputState::Failed,
                        Some(code.unwrap_or_else(|| "agent_prompt_failed".into())),
                        item.notify,
                    );
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::api::schema::{Method, Request};
    use crate::app::{App, Mode};
    use crate::config::Config;
    use crate::detect::{Agent, AgentState};
    use crate::input_draft::KeyEffect;
    use crate::workspace::Workspace;

    struct Fixture {
        app: App,
        rx: tokio::sync::mpsc::Receiver<bytes::Bytes>,
        pane: String,
    }

    fn fixture(state: AgentState) -> Fixture {
        let (_api_tx, api_rx) = tokio::sync::mpsc::unbounded_channel();
        let mut app = App::new(
            &Config::default(),
            crate::app::AppPolicy::TEST,
            None,
            api_rx,
            crate::api::EventHub::default(),
        );
        app.state.workspaces = vec![Workspace::test_new("agent")];
        app.state.ensure_test_terminals();
        app.state.active = Some(0);
        app.state.selected = 0;
        app.state.mode = Mode::Terminal;
        let pane_id = app.state.workspaces[0].tabs[0].root_pane;
        let terminal_id = app.state.workspaces[0].tabs[0].panes[&pane_id]
            .attached_terminal_id
            .clone();
        let terminal = app.state.terminals.get_mut(&terminal_id).unwrap();
        terminal.set_agent_name("reviewer".into());
        terminal.set_detected_state(Some(Agent::OpenCode), state);
        let (runtime, rx) = crate::terminal::TerminalRuntime::test_with_channel(80, 24);
        app.state.insert_test_runtime(pane_id, runtime);
        let pane = app.public_pane_id(0, pane_id).unwrap();
        Fixture { app, rx, pane }
    }

    impl Fixture {
        fn set_state(&mut self, state: AgentState) {
            let pane_id = self.app.state.workspaces[0].tabs[0].root_pane;
            let terminal_id = self.app.state.workspaces[0].tabs[0].panes[&pane_id]
                .attached_terminal_id
                .clone();
            self.app
                .state
                .terminals
                .get_mut(&terminal_id)
                .unwrap()
                .set_detected_state(Some(Agent::OpenCode), state);
        }

        fn runtime(&self) -> &crate::terminal::TerminalRuntime {
            let pane_id = self.app.state.workspaces[0].tabs[0].root_pane;
            self.app.lookup_runtime_sender(0, pane_id).unwrap()
        }

        fn call(&mut self, method: Method) -> serde_json::Value {
            let response = self.app.handle_api_request(Request {
                id: "t".into(),
                method,
            });
            serde_json::from_str(&response).unwrap()
        }

        fn enqueue(&mut self, text: &str, ttl_secs: Option<u64>) -> serde_json::Value {
            self.call(Method::AgentEnqueue(AgentEnqueueParams {
                target: "reviewer".into(),
                text: text.into(),
                ttl_secs,
                notify_failure: None,
            }))
        }

        fn item(&mut self, id: &str) -> serde_json::Value {
            let v = self.call(Method::AgentQueue(AgentQueueParams {
                target: None,
                id: Some(id.into()),
            }));
            v["result"]["items"][0].clone()
        }

        fn written(&mut self) -> String {
            let mut out = Vec::new();
            while let Ok(bytes) = self.rx.try_recv() {
                out.extend_from_slice(&bytes);
            }
            String::from_utf8_lossy(&out).into_owned()
        }

        /// Lets the delayed Enter go out, then settles the submission.
        async fn settle(&mut self) {
            tokio::time::sleep(
                crate::app::api::agents::AGENT_PROMPT_SUBMIT_DELAY + Duration::from_millis(200),
            )
            .await;
            self.app.pump_agent_queue_now();
        }
    }

    #[tokio::test]
    async fn an_idle_agent_gets_the_item_at_once() {
        let mut f = fixture(AgentState::Idle);
        let v = f.enqueue("hello queue", None);
        assert_eq!(v["result"]["type"], "agent_enqueued", "{v}");
        let id = v["result"]["item"]["id"].as_str().unwrap().to_owned();
        assert_eq!(v["result"]["item"]["pane_id"], f.pane.as_str());
        assert!(
            v["result"]["item"].get("text").is_none(),
            "text is never echoed"
        );
        assert_eq!(
            v["result"]["item"]["state"], "delivering",
            "typed at once, Enter pending"
        );
        let refused = f.call(Method::AgentDequeue(AgentDequeueParams { id: id.clone() }));
        assert_eq!(refused["error"]["code"], "queue_item_not_queued");
        f.settle().await;
        assert!(f.written().contains("hello queue"));
        assert_eq!(f.item(&id)["state"], "delivered");
    }

    #[tokio::test]
    async fn a_working_agent_holds_the_item_until_idle() {
        let mut f = fixture(AgentState::Working);
        let v = f.enqueue("later", None);
        let id = v["result"]["item"]["id"].as_str().unwrap().to_owned();
        assert_eq!(v["result"]["item"]["state"], "queued");
        assert_eq!(v["result"]["item"]["waiting_reason"], "agent_working");
        f.app.pump_agent_queue_now();
        assert_eq!(f.written(), "", "nothing is typed while working");
        f.set_state(AgentState::Idle);
        f.app.pump_agent_queue_now();
        f.settle().await;
        assert!(f.written().contains("later"));
        assert_eq!(f.item(&id)["state"], "delivered");
    }

    #[tokio::test]
    async fn a_blocked_agent_holds_the_item() {
        let mut f = fixture(AgentState::Blocked);
        let v = f.enqueue("x", None);
        assert_eq!(v["result"]["item"]["waiting_reason"], "agent_blocked");
        f.app.pump_agent_queue_now();
        assert_eq!(f.written(), "");
    }

    #[tokio::test]
    async fn a_user_draft_holds_the_item_and_the_require_idle_prompt() {
        let mut f = fixture(AgentState::Idle);
        f.runtime().draft().note(KeyEffect::Edit);
        let v = f.enqueue("reply", None);
        let id = v["result"]["item"]["id"].as_str().unwrap().to_owned();
        assert_eq!(v["result"]["item"]["waiting_reason"], "user_drafting");
        let prompt = f.app.validate_agent_prompt(
            "p".into(),
            &AgentPromptParams {
                target: "reviewer".into(),
                text: "x".into(),
                wait: None,
                require_idle: true,
            },
        );
        let code = super::super::agents::error_code_of(&prompt.err().expect("refused"));
        assert_eq!(code.as_deref(), Some("agent_user_drafting"));
        f.app.pump_agent_queue_now();
        assert_eq!(f.written(), "", "the draft is not appended to");
        f.runtime().draft().note(KeyEffect::Submit);
        f.app.pump_agent_queue_now();
        f.settle().await;
        assert!(f.written().contains("reply"));
        assert_eq!(f.item(&id)["state"], "delivered");
    }

    #[tokio::test]
    async fn items_for_one_pane_go_out_one_turn_at_a_time() {
        let mut f = fixture(AgentState::Idle);
        let first = f.enqueue("first", None)["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        let second = f.enqueue("second", None)["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        f.settle().await;
        let out = f.written();
        assert!(out.contains("first") && !out.contains("second"), "{out}");
        let waiting = f.item(&second);
        assert_eq!(waiting["state"], "queued");
        assert_eq!(waiting["position"], 1);
        assert_eq!(waiting["waiting_reason"], "settling");
        // The agent works on the first item, then becomes idle again.
        f.app.agent_queue.note_agent_working(&f.pane.clone());
        f.app.pump_agent_queue_now();
        f.settle().await;
        assert!(f.written().contains("second"));
        assert_eq!(f.item(&first)["state"], "delivered");
        assert_eq!(f.item(&second)["state"], "delivered");
    }

    #[tokio::test]
    async fn dequeue_cancels_only_waiting_items() {
        let mut f = fixture(AgentState::Working);
        let id = f.enqueue("drop me", None)["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        let v = f.call(Method::AgentDequeue(AgentDequeueParams { id: id.clone() }));
        assert_eq!(v["result"]["item"]["state"], "cancelled", "{v}");
        let again = f.call(Method::AgentDequeue(AgentDequeueParams { id }));
        assert_eq!(again["error"]["code"], "queue_item_not_queued");
        let missing = f.call(Method::AgentDequeue(AgentDequeueParams {
            id: "q999".into(),
        }));
        assert_eq!(missing["error"]["code"], "queue_item_not_found");
        f.set_state(AgentState::Idle);
        f.app.pump_agent_queue_now();
        f.settle().await;
        assert_eq!(f.written(), "");
    }

    #[tokio::test]
    async fn ttl_expires_undelivered_items() {
        let mut f = fixture(AgentState::Working);
        let id = f.enqueue("old", Some(0))["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        f.app.pump_agent_queue_now();
        assert_eq!(f.item(&id)["state"], "expired");
    }

    impl Fixture {
        /// Queues an item that is already past its ttl, to be reported to `notify`.
        fn enqueue_expired(&mut self, notify: &str) -> String {
            let v = self.call(Method::AgentEnqueue(AgentEnqueueParams {
                target: "reviewer".into(),
                text: "secret words".into(),
                ttl_secs: Some(0),
                notify_failure: Some(notify.into()),
            }));
            v["result"]["item"]["id"].as_str().unwrap().to_owned()
        }

        fn waiting(&mut self) -> Vec<serde_json::Value> {
            let v = self.call(Method::AgentQueue(AgentQueueParams {
                target: None,
                id: None,
            }));
            let items = v["result"]["items"].as_array().unwrap().clone();
            items
                .into_iter()
                .filter(|i| i["state"] == "queued")
                .collect()
        }
    }

    #[tokio::test]
    async fn expired_items_are_reported_to_the_sender_in_one_notice() {
        let mut f = fixture(AgentState::Working);
        let first = f.enqueue_expired("reviewer");
        let second = f.enqueue_expired("reviewer");
        f.app.pump_agent_queue_now();
        assert_eq!(f.item(&first)["state"], "expired");
        assert_eq!(f.waiting().len(), 1, "merged into one waiting notice");
        f.set_state(AgentState::Idle);
        f.app.pump_agent_queue_now();
        f.settle().await;
        let out = f.written();
        assert!(out.contains(&first) && out.contains(&second), "{out}");
        assert!(out.contains("expired, not delivered"), "{out}");
        assert!(!out.contains("secret words"), "the text is not repeated");
    }

    #[tokio::test]
    async fn a_notice_that_expires_makes_no_further_notice() {
        let mut f = fixture(AgentState::Working);
        f.enqueue_expired("reviewer");
        f.app.pump_agent_queue_now();
        assert_eq!(f.waiting().len(), 1);
        f.app.agent_queue.queued[0].deadline = Some(Instant::now());
        f.app.pump_agent_queue_now();
        f.app.pump_agent_queue_now();
        assert_eq!(f.waiting().len(), 0);
    }

    #[tokio::test]
    async fn no_notice_for_cancelled_items_or_a_changed_reader() {
        let mut f = fixture(AgentState::Working);
        let v = f.call(Method::AgentEnqueue(AgentEnqueueParams {
            target: "reviewer".into(),
            text: "x".into(),
            ttl_secs: None,
            notify_failure: Some("reviewer".into()),
        }));
        let id = v["result"]["item"]["id"].as_str().unwrap().to_owned();
        f.call(Method::AgentDequeue(AgentDequeueParams { id }));
        f.app.pump_agent_queue_now();
        assert_eq!(f.waiting().len(), 0);

        let mut reader = f.app.notice_target("reviewer").expect("an agent");
        reader.terminal_id = "another".into();
        f.app.agent_queue.notices.push((reader, "x".into()));
        f.app.pump_agent_queue_now();
        assert_eq!(f.waiting().len(), 0);
    }

    #[tokio::test]
    async fn a_changed_target_and_a_failed_submission_are_reported() {
        let mut f = fixture(AgentState::Working);
        let reader = f.app.notice_target("reviewer").expect("an agent");
        f.call(Method::AgentEnqueue(AgentEnqueueParams {
            target: "reviewer".into(),
            text: "x".into(),
            ttl_secs: None,
            notify_failure: Some("reviewer".into()),
        }));
        f.app.agent_queue.queued[0].terminal_id = Some("another".into());
        // A submission whose pty actor went away.
        let info = f.app.agent_queue.queued[0].info.clone();
        let (gone, completion) = std::sync::mpsc::channel();
        drop(gone);
        f.app.agent_queue.inflight.push(Inflight {
            info: info.clone(),
            completion,
            notify: Some(reader.clone()),
        });
        // A submission that ended with a write error.
        let (done, completion) = std::sync::mpsc::channel();
        done.send(Err(std::io::Error::other("write failed")))
            .unwrap();
        f.app.agent_queue.inflight.push(Inflight {
            info,
            completion,
            notify: Some(reader),
        });
        f.app.pump_agent_queue_now();
        assert_eq!(f.app.agent_queue.queued.len(), 1);
        let text = &f.app.agent_queue.queued[0].text;
        for reason in ["agent_changed", "pty actor closed", "write failed"] {
            assert!(text.contains(&format!("failed ({reason})")), "{text}");
        }
    }

    #[tokio::test]
    async fn a_long_notice_counts_the_rest_and_keeps_its_deadline_fresh() {
        let mut f = fixture(AgentState::Working);
        let reader = f.app.notice_target("reviewer").expect("an agent");
        for n in 0..MAX_NOTICE_LINES + 3 {
            f.app
                .agent_queue
                .notices
                .push((reader.clone(), format!("line {n}")));
        }
        let start = Instant::now();
        f.app.queue_failure_notices(start);
        let text = f.app.agent_queue.queued[0].text.clone();
        assert_eq!(text.lines().count(), 1 + MAX_NOTICE_LINES + 1, "{text}");
        assert!(text.ends_with("line 19\nand 3 more"), "{text}");
        let later = start + Duration::from_secs(60);
        f.app.agent_queue.notices.push((reader, "x".into()));
        f.app.queue_failure_notices(later);
        assert_eq!(
            f.app.agent_queue.queued[0].deadline,
            Some(later + NOTICE_TTL)
        );
    }

    #[tokio::test]
    async fn the_reader_check_allows_an_agent_detected_later_but_not_another_kind() {
        let mut f = fixture(AgentState::Working);
        let reader = f.app.notice_target("reviewer").expect("an agent");
        for (agent, expected) in [(None, 1), (Some(Agent::Claude), 0)] {
            f.app.agent_queue.queued.clear();
            let mut reader = reader.clone();
            reader.agent = agent;
            f.app.agent_queue.notices.push((reader, "x".into()));
            f.app.queue_failure_notices(Instant::now());
            assert_eq!(f.app.agent_queue.queued.len(), expected, "{agent:?}");
        }
    }

    #[tokio::test]
    async fn leftover_notices_are_queued_even_when_the_queue_is_empty() {
        let mut f = fixture(AgentState::Working);
        let reader = f.app.notice_target("reviewer").expect("an agent");
        f.app.agent_queue.notices.push((reader, "x".into()));
        f.app.pump_agent_queue();
        assert_eq!(f.waiting().len(), 1);
    }

    #[tokio::test]
    async fn an_unknown_notice_target_queues_nothing() {
        let mut f = fixture(AgentState::Working);
        let v = f.call(Method::AgentEnqueue(AgentEnqueueParams {
            target: "reviewer".into(),
            text: "x".into(),
            ttl_secs: None,
            notify_failure: Some("nobody".into()),
        }));
        assert_eq!(v["error"]["code"], "notify_target_not_found", "{v}");
        assert_eq!(f.waiting().len(), 0);
    }

    #[tokio::test]
    async fn bad_requests_are_refused_without_queueing() {
        let mut f = fixture(AgentState::Working);
        assert_eq!(f.enqueue("", None)["error"]["code"], "empty_agent_prompt");
        let big = "x".repeat(MAX_QUEUED_TEXT_BYTES + 1);
        assert_eq!(
            f.enqueue(&big, None)["error"]["code"],
            "queued_input_too_large"
        );
        let v = f.call(Method::AgentEnqueue(AgentEnqueueParams {
            target: "nobody".into(),
            text: "x".into(),
            ttl_secs: None,
            notify_failure: None,
        }));
        assert!(v.get("error").is_some(), "{v}");
        for _ in 0..MAX_QUEUED_PER_PANE {
            assert!(f.enqueue("x", None).get("result").is_some());
        }
        assert_eq!(f.enqueue("x", None)["error"]["code"], "queue_full");
    }

    #[tokio::test]
    async fn huge_ttl_is_refused_instead_of_overflowing() {
        let mut f = fixture(AgentState::Working);
        let v = f.enqueue("x", Some(u64::MAX));
        assert_eq!(v["error"]["code"], "invalid_ttl", "{v}");
        let v = f.enqueue("x", Some(MAX_TTL_SECS));
        assert_eq!(v["result"]["item"]["state"], "queued", "{v}");
    }

    #[tokio::test]
    async fn ids_carry_a_per_start_token_and_never_repeat() {
        let mut f = fixture(AgentState::Working);
        let a = f.enqueue("a", None)["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        let b = f.enqueue("b", None)["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        assert_ne!(a, b);
        assert!(a.starts_with(&format!("q-{}-", boot_token())), "{a}");
        let v = f.call(Method::AgentQueue(AgentQueueParams {
            target: None,
            id: Some("q-0-1".into()),
        }));
        assert_eq!(
            v["result"]["items"].as_array().unwrap().len(),
            0,
            "an old id matches nothing"
        );
    }

    #[tokio::test]
    async fn an_item_fails_when_another_agent_takes_the_pane() {
        let mut f = fixture(AgentState::Working);
        let id = f.enqueue("for opencode", None)["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        let pane_id = f.app.state.workspaces[0].tabs[0].root_pane;
        let terminal_id = f.app.state.workspaces[0].tabs[0].panes[&pane_id]
            .attached_terminal_id
            .clone();
        f.app
            .state
            .terminals
            .get_mut(&terminal_id)
            .unwrap()
            .set_detected_state(Some(Agent::Codex), AgentState::Idle);
        f.app.pump_agent_queue_now();
        let item = f.item(&id);
        assert_eq!(item["state"], "failed", "{item}");
        assert_eq!(item["error"], "agent_changed");
        assert_eq!(f.written(), "", "nothing is typed into the new agent");
    }

    #[tokio::test]
    async fn require_idle_prompts_wait_while_a_queued_turn_settles() {
        let mut f = fixture(AgentState::Idle);
        f.enqueue("queued first", None);
        f.settle().await;
        let probe = AgentPromptParams {
            target: "reviewer".into(),
            text: "direct".into(),
            wait: None,
            require_idle: true,
        };
        let refused = f
            .app
            .validate_agent_prompt("p".into(), &probe)
            .err()
            .expect("settling");
        assert_eq!(
            super::super::agents::error_code_of(&refused).as_deref(),
            Some("agent_settling")
        );
        // Without any work, the gate opens after SETTLE_WITHOUT_WORK.
        let pane = f.pane.clone();
        f.app.agent_queue.gates.get_mut(&pane).unwrap().delivered_at =
            Instant::now() - SETTLE_WITHOUT_WORK - Duration::from_millis(1);
        assert!(f.app.validate_agent_prompt("p".into(), &probe).is_ok());
        f.app.pump_agent_queue_now();
        assert!(
            f.app.agent_queue.gates.is_empty(),
            "idle gates are forgotten"
        );
    }

    #[tokio::test]
    async fn settle_only_never_types() {
        let mut f = fixture(AgentState::Idle);
        f.app.agent_queue.queued.push_back(QueuedItem {
            info: QueuedInputInfo {
                id: "q-x-1".into(),
                target: "reviewer".into(),
                pane_id: f.pane.clone(),
                state: QueuedInputState::Queued,
                chars: 1,
                position: None,
                waiting_reason: None,
                enqueued_unix_ms: 0,
                finished_unix_ms: None,
                error: None,
            },
            text: "z".into(),
            deadline: None,
            terminal_id: None,
            agent: None,
            missing_since: None,
            notify: None,
            notice_lines: 0,
        });
        f.app.settle_agent_queue_inflight();
        assert_eq!(f.app.agent_queue.queued_total(), 1);
        assert_eq!(f.written(), "");
    }

    /// Exports the queue of `old` through JSON into a fresh server, as a live handoff does.
    #[cfg(unix)]
    fn hand_over(old: &mut Fixture, state: AgentState) -> Fixture {
        let value = old.app.export_agent_queue().expect("queue exports");
        let encoded = serde_json::to_string(&value).unwrap();
        let mut new = fixture(state);
        // The replacement keeps public pane ids but allocates new terminal ids.
        let encoded = encoded.replace(&old.pane, &new.pane);
        assert_ne!(
            old.app.queue_target_identity(&old.pane).unwrap().0,
            new.app.queue_target_identity(&new.pane).unwrap().0
        );
        new.app
            .import_agent_queue(serde_json::from_str(&encoded).unwrap());
        new
    }

    #[cfg(unix)]
    impl Fixture {
        fn end_import_hold(&mut self) {
            assert!(self.app.agent_queue.hold_until.take().is_some());
        }
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn a_handoff_carries_waiting_items_in_order_and_holds_them_first() {
        let mut old = fixture(AgentState::Working);
        let first = old.enqueue("first", Some(600))["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        let second = old.enqueue("second", None)["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        let mut new = hand_over(&mut old, AgentState::Idle);
        new.app.pump_agent_queue_now();
        assert_eq!(
            new.written(),
            "",
            "a restored agent can look idle too early"
        );
        assert_eq!(new.item(&first)["waiting_reason"], "settling");
        assert_eq!(new.item(&second)["position"], 2);
        assert!(new.app.agent_queue.queued[0].deadline.is_some());
        assert!(new.app.agent_queue.queued[1].deadline.is_none());

        new.end_import_hold();
        new.app.pump_agent_queue_now();
        new.settle().await;
        let written = new.written();
        assert!(written.contains("first") && !written.contains("second"));
        assert_eq!(new.item(&first)["state"], "delivered");
        assert_eq!(old.written(), "", "the old server typed nothing");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn a_handoff_keeps_finished_items_and_the_turn_gate() {
        let mut old = fixture(AgentState::Idle);
        let done = old.enqueue("done", None)["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        old.settle().await;
        old.enqueue("next", None);
        let mut new = hand_over(&mut old, AgentState::Idle);
        assert_eq!(new.item(&done)["state"], "delivered");
        new.end_import_hold();
        new.app.pump_agent_queue_now();
        assert_eq!(
            new.written(),
            "",
            "the turn before the handoff still settles"
        );
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn a_handoff_keeps_the_users_draft_apart_from_queued_input() {
        let mut old = fixture(AgentState::Idle);
        old.runtime().draft().note(KeyEffect::Edit);
        let id = old.enqueue("reply", None)["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        let mut new = hand_over(&mut old, AgentState::Idle);
        new.end_import_hold();
        new.app.pump_agent_queue_now();
        assert_eq!(new.written(), "");
        assert_eq!(new.item(&id)["waiting_reason"], "user_drafting");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn a_handoff_does_not_rebind_items_whose_target_changed() {
        let mut old = fixture(AgentState::Working);
        let id = old.enqueue("for the earlier agent", None)["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned();
        old.app.agent_queue.queued[0].terminal_id = Some("earlier-terminal".into());
        let mut new = hand_over(&mut old, AgentState::Idle);
        new.end_import_hold();
        new.app.pump_agent_queue_now();
        assert_eq!(new.written(), "");
        assert_eq!(new.item(&id)["error"], "agent_changed");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn a_failure_after_the_handoff_still_reaches_the_sender() {
        let mut old = fixture(AgentState::Working);
        let pane = old.pane.clone();
        old.enqueue_expired(&pane);
        let mut new = hand_over(&mut old, AgentState::Working);
        new.app.pump_agent_queue_now();
        let waiting = new.waiting();
        assert_eq!(waiting.len(), 1, "{waiting:?}");
        assert!(new.app.agent_queue.queued[0].text.contains("expired"));
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn text_that_does_not_fit_fails_visibly_instead_of_failing_the_handoff() {
        let mut old = fixture(AgentState::Working);
        let big = "x".repeat(MAX_QUEUED_TEXT_BYTES);
        let ids: Vec<String> = (0..9)
            .map(|_| {
                old.enqueue(&big, None)["result"]["item"]["id"]
                    .as_str()
                    .unwrap()
                    .to_owned()
            })
            .collect();
        let mut new = hand_over(&mut old, AgentState::Working);
        assert_eq!(new.item(&ids[0])["state"], "queued");
        assert_eq!(new.item(&ids[8])["error"], "handoff_queue_too_large");
        assert_eq!(
            old.item(&ids[8])["state"],
            "queued",
            "a rollback loses nothing"
        );
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn an_unreadable_queue_is_dropped_without_a_panic() {
        let mut f = fixture(AgentState::Idle);
        f.app
            .import_agent_queue(serde_json::json!({"items": [{"unknown": 1}]}));
        assert!(f.app.agent_queue.is_idle());
    }

    #[cfg(unix)]
    struct SavedQueue {
        dir: std::path::PathBuf,
        path: std::path::PathBuf,
    }

    #[cfg(unix)]
    impl SavedQueue {
        fn new(name: &str) -> Self {
            let dir = std::env::temp_dir().join(format!("hq-{}-{name}", std::process::id()));
            std::fs::create_dir_all(&dir).unwrap();
            let path = dir.join("agent-queue.json");
            Self { dir, path }
        }

        fn text(&self) -> String {
            std::fs::read_to_string(&self.path).unwrap_or_default()
        }

        fn age(&self, by: Duration) {
            let mut value: serde_json::Value = serde_json::from_str(&self.text()).unwrap();
            let saved = value["saved_unix_ms"].as_u64().unwrap();
            value["saved_unix_ms"] = (saved - by.as_millis() as u64).into();
            std::fs::write(&self.path, value.to_string()).unwrap();
        }

        /// A server started after `old` died without any goodbye.
        fn restart(&self, old: &Fixture, state: AgentState) -> Fixture {
            let mut new = fixture(state);
            std::fs::write(&self.path, self.text().replace(&old.pane, &new.pane)).unwrap();
            // Another process has another id token; here both share one.
            new.app.agent_queue.next_id = old.app.agent_queue.next_id + 100;
            new.app.set_agent_queue_store(true, self.path.clone());
            new.app.restore_agent_queue();
            new
        }
    }

    #[cfg(unix)]
    impl Drop for SavedQueue {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.dir);
        }
    }

    #[cfg(unix)]
    fn id_of(response: &serde_json::Value) -> String {
        response["result"]["item"]["id"]
            .as_str()
            .unwrap()
            .to_owned()
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn waiting_items_survive_a_crash_and_the_file_goes_once_they_are_delivered() {
        use std::os::unix::fs::PermissionsExt;
        let saved = SavedQueue::new("crash");
        let mut old = fixture(AgentState::Working);
        old.app.set_agent_queue_store(true, saved.path.clone());
        let first = id_of(&old.enqueue("first", Some(600)));
        let second = id_of(&old.enqueue("second", None));
        let mode = std::fs::metadata(&saved.path).unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o600);

        let mut new = saved.restart(&old, AgentState::Idle);
        new.app.pump_agent_queue_now();
        assert_eq!(new.written(), "", "a resumed agent can look idle too early");
        assert!(saved.text().contains("first"), "still waiting, still saved");
        new.end_import_hold();
        new.app.pump_agent_queue_now();
        new.settle().await;
        assert_eq!(new.item(&first)["state"], "delivered");
        assert_eq!(new.item(&second)["state"], "queued");
        assert!(!saved.text().contains("first") && saved.text().contains("second"));

        new.call(Method::AgentDequeue(AgentDequeueParams { id: second }));
        assert!(!saved.path.exists(), "no text stays on disk");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn an_item_being_typed_at_the_crash_is_reported_and_not_typed_again() {
        let saved = SavedQueue::new("typing");
        let mut old = fixture(AgentState::Idle);
        old.app.set_agent_queue_store(true, saved.path.clone());
        let pane = old.pane.clone();
        let id = id_of(&old.call(Method::AgentEnqueue(AgentEnqueueParams {
            target: "reviewer".into(),
            text: "only once".into(),
            ttl_secs: None,
            notify_failure: Some(pane),
        })));
        assert!(old.written().contains("only once"));
        assert!(saved.text().contains(&id) && !saved.text().contains("only once"));

        let mut new = saved.restart(&old, AgentState::Idle);
        assert_eq!(new.item(&id)["error"], "delivery_unknown");
        new.end_import_hold();
        new.app.pump_agent_queue_now();
        let written = new.written();
        assert!(!written.contains("only once"));
        assert!(written.contains("delivery_unknown"), "{written}");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn time_spent_switched_off_counts_against_the_ttl() {
        let saved = SavedQueue::new("ttl");
        let mut old = fixture(AgentState::Working);
        old.app.set_agent_queue_store(true, saved.path.clone());
        let short = id_of(&old.enqueue("short", Some(600)));
        let long = id_of(&old.enqueue("long", Some(7200)));
        let open_ended = id_of(&old.enqueue("open ended", None));
        saved.age(Duration::from_secs(3600));
        let mut new = saved.restart(&old, AgentState::Working);
        assert_eq!(new.item(&short)["state"], "expired");
        assert_eq!(new.item(&long)["state"], "queued");
        assert_eq!(new.item(&open_ended)["state"], "queued");

        saved.age(Duration::from_secs(MAX_TTL_SECS + 60));
        let mut late = saved.restart(&new, AgentState::Working);
        assert_eq!(late.item(&open_ended)["state"], "expired");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn agents_that_resume_slowly_after_a_restart_are_waited_for() {
        let saved = SavedQueue::new("slow");
        let mut old = fixture(AgentState::Working);
        old.app.set_agent_queue_store(true, saved.path.clone());
        let id = id_of(&old.enqueue("wait for me", None));
        let mut new = saved.restart(&old, AgentState::Idle);
        let pane_id = new.app.state.workspaces[0].tabs[0].root_pane;
        let terminal_id = new.app.state.workspaces[0].tabs[0].panes[&pane_id]
            .attached_terminal_id
            .clone();
        let terminal = new.app.state.terminals.get_mut(&terminal_id).unwrap();
        terminal.set_detected_state(None, AgentState::Unknown);
        let now = Instant::now();
        new.app.check_queue_targets(now);
        new.app.check_queue_targets(now + GONE_GRACE * 2);
        assert_eq!(new.app.agent_queue.queued_total(), 1);
        new.app.check_queue_targets(now + GONE_GRACE * 11);
        assert_eq!(new.item(&id)["error"], "agent_gone");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn nothing_is_restored_into_a_new_session_or_from_a_damaged_file() {
        let saved = SavedQueue::new("damaged");
        let mut old = fixture(AgentState::Working);
        old.app.set_agent_queue_store(true, saved.path.clone());
        old.enqueue("text", None);
        let good = saved.text();
        for content in [
            "",
            "{\"version\":1",
            &good.replace("\"version\":1", "\"version\":9"),
        ] {
            std::fs::write(&saved.path, content).unwrap();
            let new = saved.restart(&old, AgentState::Idle);
            assert!(new.app.agent_queue.is_idle(), "{content}");
        }
        std::fs::write(&saved.path, &good).unwrap();
        let mut empty = fixture(AgentState::Idle);
        empty.app.state.workspaces.clear();
        empty.app.set_agent_queue_store(true, saved.path.clone());
        empty.app.restore_agent_queue();
        assert!(empty.app.agent_queue.is_idle());
        empty.app.pump_agent_queue();
        assert!(!saved.path.exists(), "the leftover is removed");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn a_failed_write_never_leaves_text_that_could_arrive_twice() {
        let saved = SavedQueue::new("failed-write");
        let mut f = fixture(AgentState::Working);
        f.app.set_agent_queue_store(true, saved.path.clone());
        let id = id_of(&f.enqueue("text", None));
        assert!(saved.text().contains("text"));

        // A directory in the way of the temporary file: writing fails, removing works.
        let temporary = saved.path.with_extension("json.tmp");
        std::fs::create_dir(&temporary).unwrap();
        f.set_state(AgentState::Idle);
        f.app.pump_agent_queue_now();
        assert!(!saved.path.exists());
        assert_eq!(f.written(), "", "the leftover cannot be cleared: hold back");
        assert_eq!(f.item(&id)["state"], "queued");

        std::fs::remove_dir(&temporary).unwrap();
        f.app.pump_agent_queue_now();
        assert!(f.written().contains("text"));
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn a_committing_handoff_leaves_no_file_and_a_failed_one_saves_again() {
        let saved = SavedQueue::new("release");
        let mut f = fixture(AgentState::Working);
        f.app.set_agent_queue_store(true, saved.path.clone());
        f.enqueue("text", None);
        std::fs::write(saved.path.with_extension("json.tmp"), "interrupted").unwrap();
        f.app.release_saved_agent_queue().unwrap();
        assert_eq!(std::fs::read_dir(&saved.dir).unwrap().count(), 0);
        f.app.pump_agent_queue_now();
        assert!(saved.text().contains("text"), "rolled back: still ours");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn switching_the_store_off_removes_the_file_and_keeps_the_queue() {
        let saved = SavedQueue::new("off");
        let mut f = fixture(AgentState::Working);
        f.app.set_agent_queue_store(true, saved.path.clone());
        let id = id_of(&f.enqueue("text", None));
        assert!(saved.path.exists());
        f.app.set_agent_queue_store(false, saved.path.clone());
        f.enqueue("more", None);
        assert!(!saved.path.exists());
        assert_eq!(f.item(&id)["state"], "queued");
    }

    #[tokio::test]
    async fn a_pane_without_an_agent_is_told_apart_from_an_unknown_target() {
        let mut f = fixture(AgentState::Idle);
        let ws = Workspace::test_new("shell");
        f.app.state.workspaces.push(ws);
        f.app.state.ensure_test_terminals();
        let root = f.app.state.workspaces[1].tabs[0].root_pane;
        let shell = f.app.public_pane_id(1, root).unwrap();
        let mut message = |target: &str| {
            let v = f.call(Method::AgentEnqueue(AgentEnqueueParams {
                target: target.into(),
                text: "hi".into(),
                ttl_secs: None,
                notify_failure: None,
            }));
            assert_eq!(v["error"]["code"], "agent_not_found");
            v["error"]["message"].as_str().unwrap().to_owned()
        };
        assert!(message(&shell).contains("no agent is running in pane"));
        assert!(message("nobody").contains("not found"));
    }

    #[tokio::test]
    async fn pane_move_is_disabled_unless_configured() {
        let mut f = fixture(AgentState::Idle);
        let move_params: crate::api::schema::PaneMoveParams = serde_json::from_value(
            serde_json::json!({"pane_id": f.pane, "destination": {"type": "new_tab"}}),
        )
        .expect("pane move params");
        let v = f.call(Method::PaneMove(move_params.clone()));
        assert_eq!(v["error"]["code"], "pane_move_disabled", "{v}");
        f.app.state.pane_move_enabled = true;
        let v = f.call(Method::PaneMove(move_params));
        assert_ne!(v["error"]["code"], "pane_move_disabled", "{v}");
    }
}
