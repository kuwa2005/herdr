//! `herdr restart`: stop the local server and start a fresh one.
//!
//! Stopping the server ends every pane process, including the shell that ran
//! this command when it runs inside one of the server's own panes. In that
//! case the work is handed to a detached worker (its own session, so the
//! pane's hangup does not reach it) and this command returns at once.
//!
//! Attached local clients see the server shut down; because the restart
//! marker was written first, they wait for the new server and reattach
//! instead of exiting (see `client::reattach_after_restart`).

use std::io;
use std::path::Path;

const WORKER_ARG: &str = "--worker";
const WORKER_LOG_NAME: &str = "herdr-restart.log";

pub(super) fn run_restart_command(args: &[String]) -> io::Result<i32> {
    let worker = match args {
        [] => false,
        [arg] if arg == WORKER_ARG => true,
        _ => {
            eprintln!("usage: herdr restart");
            return Ok(2);
        }
    };

    if super::target::is_remote() {
        eprintln!("herdr restart only restarts the local server; run it on that machine");
        return Ok(2);
    }

    if !worker && runs_inside_active_server_pane() {
        return spawn_detached_worker();
    }
    Ok(restart_server())
}

/// True when this process is a pane of the server that is about to stop.
fn runs_inside_active_server_pane() -> bool {
    let in_pane = std::env::var(crate::integration::HERDR_PANE_ID_ENV_VAR)
        .is_ok_and(|pane| !pane.trim().is_empty());
    let pane_socket = std::env::var_os(crate::api::SOCKET_PATH_ENV_VAR);
    in_pane
        && pane_socket
            .is_some_and(|socket| Path::new(&socket) == crate::session::active_api_socket_path())
}

fn spawn_detached_worker() -> io::Result<i32> {
    let exe = crate::platform::launch_executable()?;
    let log_path = crate::session::data_dir().join(WORKER_LOG_NAME);
    if let Some(parent) = log_path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let log = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_path)?;
    let mut command = std::process::Command::new(exe);
    command
        .arg("restart")
        .arg(WORKER_ARG)
        .stdin(std::process::Stdio::null())
        .stdout(log.try_clone()?)
        .stderr(log);
    // The new server must not inherit this pane's identity.
    for key in [
        crate::integration::HERDR_PANE_ID_ENV_VAR,
        crate::integration::HERDR_TAB_ID_ENV_VAR,
        crate::integration::HERDR_WORKSPACE_ID_ENV_VAR,
        crate::HERDR_ENV_VAR,
    ] {
        command.env_remove(key);
    }
    crate::platform::detach_server_daemon_command(&mut command);
    command.spawn()?;
    println!(
        "restarting the herdr server; panes restart and attached screens reconnect (log: {})",
        log_path.display()
    );
    Ok(0)
}

fn restart_server() -> i32 {
    if let Err(err) = crate::session::mark_restart_requested() {
        // Without the marker, attached screens exit instead of reconnecting.
        eprintln!(
            "herdr restart: could not record the restart ({err}); attached screens will exit"
        );
    }

    match crate::server::autodetect::is_server_listening() {
        Ok(true) => {
            if let Err(err) = crate::session::stop_active_server() {
                eprintln!("herdr restart: could not stop the server: {err}");
                return 1;
            }
            println!("stopped the herdr server");
        }
        Ok(false) => println!("no herdr server was running; starting one"),
        Err(err) => {
            eprintln!("herdr restart: could not check the server: {err}");
            return 1;
        }
    }

    let started = crate::server::autodetect::spawn_server_daemon().and_then(|_| {
        crate::server::autodetect::wait_for_server_socket(
            &crate::server::socket_paths::client_socket_path(),
            crate::server::autodetect::SERVER_READY_TIMEOUT,
        )
    });
    match started {
        Ok(()) => {
            println!("started the herdr server");
            0
        }
        Err(err) => {
            eprintln!("herdr restart: could not start the server: {err}");
            1
        }
    }
}
