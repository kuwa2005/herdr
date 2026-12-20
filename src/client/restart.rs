//! Reattach after `herdr restart` instead of exiting.
//!
//! `herdr restart` records a restart marker before it stops the server. A
//! local client that then sees the server shut down waits for the old server
//! to go away and the new one to listen, and runs itself again so it attaches
//! from a clean state. A plain `herdr server stop` writes no marker, so the
//! client still exits as before.

use std::io::{self, Write};
use std::time::{Duration, Instant};

use super::errors::ClientError;

/// How long to wait for the old server to release its socket.
const OLD_SERVER_GONE_TIMEOUT: Duration = Duration::from_secs(10);
/// How long to wait for the new server once the old one is gone.
const NEW_SERVER_READY_TIMEOUT: Duration = Duration::from_secs(30);
const POLL_INTERVAL: Duration = Duration::from_millis(50);

/// Whether *err* ended a local session that `herdr restart` is restarting.
pub(super) fn should_reattach(err: &ClientError) -> bool {
    matches!(err, ClientError::ServerShutdown { reason } if reason.as_deref() != Some("detached"))
        && !super::handshake::is_remote_client_process()
        && crate::session::restart_recently_requested()
}

/// Wait for the restarted server and run this client again; never returns.
pub(super) fn reattach_after_restart() -> ! {
    let _ = writeln!(
        io::stderr(),
        "herdr: the server is restarting; reconnecting..."
    );
    let deadline = Instant::now() + OLD_SERVER_GONE_TIMEOUT;
    // The shutdown notice can arrive before the old server closes its socket.
    while Instant::now() < deadline
        && crate::server::autodetect::is_server_listening().unwrap_or(false)
    {
        std::thread::sleep(POLL_INTERVAL);
    }
    let ready = crate::server::autodetect::wait_for_server_socket(
        &crate::server::socket_paths::client_socket_path(),
        NEW_SERVER_READY_TIMEOUT,
    );
    if let Err(err) = ready {
        let _ = writeln!(io::stderr(), "herdr: {err}");
        std::process::exit(1);
    }
    let err = crate::platform::reexec_current_process();
    let _ = writeln!(
        io::stderr(),
        "herdr: could not reattach ({err}); run herdr again"
    );
    std::process::exit(1);
}
