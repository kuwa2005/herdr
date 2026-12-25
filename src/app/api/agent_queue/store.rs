//! Keeps queued agent input on disk, so a crash, a power cut or a normal server
//! restart does not lose it (`[session] persist_agent_queue`, on by default).
//!
//! The file sits next to the saved session, is readable by its owner only, and
//! exists only while something is waiting. It is rewritten whenever the queue
//! changes. The write and rename happen in the server loop, which is enough to
//! survive a crash of the server; flushing to the device can take long on a busy
//! disk, so a worker thread does it. A power cut can therefore undo the last
//! moments: a message queued then is lost, one delivered then can arrive again.
//!
//! When the file cannot be written it is removed, so that it never brings back
//! text that was delivered or cancelled meanwhile. When even that fails, nothing
//! is delivered until it works again.
//!
//! An item is written as `delivering` before its text is typed. If the server
//! dies before the outcome is known, the next one reports the item as
//! `delivery_unknown` instead of typing the text a second time.

use std::path::{Path, PathBuf};
use std::sync::mpsc::{Receiver, Sender};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use super::handoff::CarriedQueue;
use super::{unix_ms, QueuedItem, MAX_TTL_SECS};

const FILE_NAME: &str = "agent-queue.json";
const FILE_VERSION: u32 = 1;
/// Nothing is delivered for this long after a restart: agents are being resumed
/// and can look idle before their conversation is back.
const RESTORE_HOLD: Duration = Duration::from_secs(30);
/// Resumed agents start one after the other and can take long to be detected.
const RESTORE_GONE_GRACE: Duration = Duration::from_secs(10 * 60);
/// A waiting queue is written again this often, so that the time in the file
/// tells roughly when the server stopped.
const REFRESH_INTERVAL: Duration = Duration::from_secs(60 * 60);
/// Pause after a failed write.
const RETRY_INTERVAL: Duration = Duration::from_secs(10);
/// Largest total of queued text saved, as encoded JSON.
const MAX_SAVED_TEXT_BYTES: usize = 16 * 1024 * 1024;

#[derive(Serialize, Deserialize)]
struct StoredQueue {
    version: u32,
    saved_unix_ms: u64,
    queue: CarriedQueue,
}

pub(super) struct QueueStore {
    path: PathBuf,
    flush: Option<Sender<()>>,
    /// When the file was last written or a write last failed.
    last_attempt: Option<(Instant, bool)>,
}

impl QueueStore {
    fn new(path: PathBuf) -> Self {
        let (flush, requests) = std::sync::mpsc::channel();
        let worker_path = path.clone();
        let worker = crate::thread_spawn::spawn_named("herdr-queue-flush", move || {
            flush_on_request(&worker_path, &requests)
        });
        if let Err(err) = &worker {
            tracing::warn!(err = %err, "queued agent input is saved without flushing to the device");
        }
        Self {
            path,
            flush: worker.is_ok().then_some(flush),
            last_attempt: None,
        }
    }

    fn write(&self, stored: &StoredQueue) -> std::io::Result<()> {
        use std::io::Write;
        if let Some(parent) = self.path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let temporary = temporary_path(&self.path);
        remove_if_present(&temporary)?;
        let encoded = serde_json::to_vec(stored)?;
        let mut file = crate::platform::create_config_temporary(&temporary, true)?;
        let written = file.write_all(&encoded);
        drop(file);
        written.and_then(|()| crate::platform::replace_file(&temporary, &self.path))
    }

    /// Whether the last write succeeded less than `REFRESH_INTERVAL` ago.
    pub(super) fn is_fresh(&self, now: Instant) -> bool {
        self.last_attempt
            .is_none_or(|(at, _)| now.saturating_duration_since(at) < REFRESH_INTERVAL)
    }

    fn request_flush(&self) {
        if let Some(flush) = &self.flush {
            let _ = flush.send(());
        }
    }
}

fn flush_on_request(path: &Path, requests: &Receiver<()>) {
    while requests.recv().is_ok() {
        // One flush covers every change made so far.
        while requests.try_recv().is_ok() {}
        let file = match std::fs::File::open(path) {
            Ok(file) => file.sync_all(),
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
            Err(err) => Err(err),
        };
        let parent = path.parent().unwrap_or_else(|| Path::new("."));
        if let Err(err) = file.and_then(|()| crate::platform::sync_parent_directory(parent)) {
            tracing::warn!(err = %err, "queued agent input not flushed to the device");
        }
    }
}

fn temporary_path(path: &Path) -> PathBuf {
    path.with_extension("json.tmp")
}

/// Removes the saved queue and what an interrupted write left behind.
fn remove_saved(path: &Path) -> std::io::Result<()> {
    let temporary = remove_if_present(&temporary_path(path));
    remove_if_present(path).and(temporary)
}

fn remove_if_present(path: &Path) -> std::io::Result<()> {
    match std::fs::remove_file(path) {
        Err(err) if err.kind() != std::io::ErrorKind::NotFound => Err(err),
        _ => Ok(()),
    }
}

impl crate::app::App {
    /// Turns saving on or off, following the configuration.
    pub(crate) fn configure_agent_queue_store(&mut self, enabled: bool) {
        if self.policy.persist_session {
            self.set_agent_queue_store(enabled, crate::session::data_dir().join(FILE_NAME));
        }
    }

    pub(super) fn set_agent_queue_store(&mut self, enabled: bool, path: PathBuf) {
        if !enabled {
            let was_enabled = self.agent_queue.store.take().is_some();
            // While a handoff can still fail, the file belongs to the old server.
            if !was_enabled && !self.policy.restore_session {
                return;
            }
            if let Err(err) = remove_saved(&path) {
                tracing::warn!(err = %err, "saved agent input not removed");
            }
        } else if self.agent_queue.store.is_none() {
            self.agent_queue.store = Some(QueueStore::new(path));
            // Replaces whatever an earlier server left there.
            self.agent_queue.dirty = true;
        }
    }

    /// Removes the saved queue just before another server takes the queue over:
    /// a version without this file would leave it behind, and a later start would
    /// deliver everything again. If the handoff still fails, the queue is saved anew.
    pub(crate) fn release_saved_agent_queue(&mut self) -> std::io::Result<()> {
        self.agent_queue.dirty = true;
        match &self.agent_queue.store {
            Some(store) => remove_saved(&store.path),
            None => Ok(()),
        }
    }

    /// Writes the queue if it changed. `delivering` is an item taken out of the
    /// queue whose text is about to be typed. False when a restart could bring
    /// back text that is no longer waiting; then nothing may be typed.
    pub(super) fn save_agent_queue(&mut self, delivering: Option<&QueuedItem>) -> bool {
        let now = Instant::now();
        if delivering.is_none() {
            let retry_later = self.agent_queue.store.as_ref().is_some_and(|store| {
                store.last_attempt.is_some_and(|(at, written)| {
                    !written && now.saturating_duration_since(at) < RETRY_INTERVAL
                })
            });
            if !self.agent_queue.dirty || retry_later {
                return true;
            }
        }
        self.agent_queue.dirty = false;
        if self.agent_queue.store.is_none() {
            return true;
        }
        let queue = self.waiting_agent_input(now, delivering, MAX_SAVED_TEXT_BYTES);
        let Some(store) = &mut self.agent_queue.store else {
            return true;
        };
        let result = if queue.items.is_empty() {
            remove_saved(&store.path)
        } else {
            store.write(&StoredQueue {
                version: FILE_VERSION,
                saved_unix_ms: unix_ms(),
                queue,
            })
        };
        store.last_attempt = Some((now, result.is_ok()));
        let safe = match result {
            Ok(()) => true,
            Err(err) => {
                tracing::warn!(err = %err, "queued agent input not saved; a restart would lose it");
                self.agent_queue.dirty = true;
                remove_saved(&store.path).is_ok()
            }
        };
        store.request_flush();
        safe
    }

    /// Takes over what an earlier server left behind. Call it after the session
    /// was restored and before the server loop starts.
    pub(crate) fn restore_agent_queue(&mut self) {
        let Some(store) = &self.agent_queue.store else {
            return;
        };
        let content = match std::fs::read(&store.path) {
            Ok(content) => content,
            Err(err) => {
                if err.kind() != std::io::ErrorKind::NotFound {
                    tracing::warn!(err = %err, "saved agent input not readable; dropped");
                }
                return;
            }
        };
        let stored: StoredQueue = match serde_json::from_slice(&content) {
            Ok(stored) => stored,
            Err(err) => {
                tracing::warn!(err = %err, "saved agent input not readable; dropped");
                return;
            }
        };
        if stored.version != FILE_VERSION {
            tracing::warn!(
                version = stored.version,
                "saved agent input has an unknown version; dropped"
            );
            return;
        }
        if self.state.workspaces.is_empty() {
            // Without the old panes, an id could name an unrelated new pane.
            tracing::warn!("saved agent input dropped: the session was not restored");
            return;
        }
        let mut queue = stored.queue;
        let away_ms = unix_ms().saturating_sub(stored.saved_unix_ms);
        for item in &mut queue.items {
            item.remaining_ms = match item.remaining_ms {
                Some(remaining) => Some(remaining.saturating_sub(away_ms)),
                // Too old to still be what the sender wants.
                None if away_ms > MAX_TTL_SECS * 1000 => Some(0),
                None => None,
            };
        }
        // The panes were started anew: no turn is running and nothing is typed.
        queue.gates.clear();
        queue.drafting.clear();
        tracing::info!(
            queued = queue.items.len(),
            away_secs = away_ms / 1000,
            "restored queued agent input of the previous server"
        );
        self.take_over_agent_queue(queue, RESTORE_HOLD);
        self.agent_queue.gone_grace_until = Instant::now().checked_add(RESTORE_GONE_GRACE);
    }
}
