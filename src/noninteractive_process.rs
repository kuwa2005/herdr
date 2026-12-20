use std::{ffi::OsStr, process::Command};

/// Builds a subprocess whose stdio is controlled by the caller and which never opens a Windows console.
pub(crate) fn command(program: impl AsRef<OsStr>) -> Command {
    let mut command = Command::new(program);
    crate::platform::configure_background_command(&mut command);
    command
}

pub(crate) fn curl_command() -> Command {
    command("curl")
}

/// Arguments that keep curl on HTTPS, including every redirect it follows.
pub(crate) const HTTPS_ONLY_CURL_ARGS: [&str; 5] =
    ["--proto", "=https", "--proto-redir", "=https", "--tlsv1.2"];

/// A curl command that refuses plain HTTP and other schemes, even after a redirect.
///
/// Use this for every download Herdr trusts: update manifests, release binaries, and
/// remote-host assets. A redirect to `http://` would otherwise let a network attacker
/// swap the content before any checksum is checked.
pub(crate) fn https_curl_command() -> Command {
    let mut command = curl_command();
    command.args(HTTPS_ONLY_CURL_ARGS);
    command
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn https_curl_command_restricts_protocols_and_redirects() {
        let command = https_curl_command();
        let args: Vec<_> = command
            .get_args()
            .map(|arg| arg.to_string_lossy().into_owned())
            .collect();
        assert_eq!(
            args,
            ["--proto", "=https", "--proto-redir", "=https", "--tlsv1.2"]
        );
    }
}
