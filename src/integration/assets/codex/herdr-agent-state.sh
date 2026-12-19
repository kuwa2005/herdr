#!/bin/sh
# installed by herdr
# managed by herdr; reinstalling or updating the integration overwrites this file.
# add custom hooks beside this file instead of editing it.
# HERDR_INTEGRATION_ID=codex
# HERDR_INTEGRATION_VERSION=11

set -eu

action="${1:-}"
hook_input_file="$(mktemp "${TMPDIR:-/tmp}/herdr-codex-hook.XXXXXX")" || exit 0
trap 'rm -f "$hook_input_file"' EXIT HUP INT TERM
cat >"$hook_input_file" 2>/dev/null || true

case "$action" in
  session) ;;
  *) exit 0 ;;
esac

command -v python3 >/dev/null 2>&1 || exit 0
# Codex can run hooks in a shared app-server daemon that does not inherit the
# pane's HERDR_* environment. Without it, the session report finds the pane by
# asking the local Herdr servers (see find_pane_by_cwd below).
if [ "${HERDR_ENV:-}" != "1" ] || [ -z "${HERDR_SOCKET_PATH:-}" ] || [ -z "${HERDR_PANE_ID:-}" ]; then
  unset HERDR_PANE_ID HERDR_SOCKET_PATH
fi

HERDR_ACTION="$action" HERDR_HOOK_INPUT_FILE="$hook_input_file" python3 - <<'PY'
import glob
import json
import os
import random
import socket
import time

source = "herdr:codex"
action = os.environ.get("HERDR_ACTION", "")
pane_id = os.environ.get("HERDR_PANE_ID")
socket_path = os.environ.get("HERDR_SOCKET_PATH")
hook_input_file = os.environ.get("HERDR_HOOK_INPUT_FILE")

hook_input = {}
if hook_input_file:
    try:
        with open(hook_input_file, encoding="utf-8") as handle:
            content = handle.read()
        if content.strip():
            hook_input = json.loads(content)
    except Exception:
        hook_input = {}

hook_event_name = str(hook_input.get("hook_event_name") or "")
if hook_event_name and hook_event_name != "SessionStart":
    raise SystemExit(0)

request_id = f"{source}:{int(time.time() * 1000)}:{random.randrange(1_000_000):06d}"
report_seq = time.time_ns()
session_id = hook_input.get("session_id")
agent_session_id = session_id if isinstance(session_id, str) and session_id else None
transcript_path = hook_input.get("transcript_path")
if not isinstance(transcript_path, str) or not transcript_path.strip():
    raise SystemExit(0)
inherited_session_id = os.environ.get("CODEX_THREAD_ID")
if inherited_session_id and inherited_session_id != agent_session_id:
    raise SystemExit(0)
session_start_source = hook_input.get("source") if hook_event_name == "SessionStart" else None
if not isinstance(session_start_source, str) or not session_start_source:
    session_start_source = None


def herdr_request(path, method, params):
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(0.5)
    try:
        client.connect(path)
        client.sendall((json.dumps({"id": f"{source}:{method}", "method": method, "params": params}) + "\n").encode())
        data = b""
        while not data.endswith(b"\n") and len(data) < 4 * 1024 * 1024:
            chunk = client.recv(65536)
            if not chunk:
                break
            data += chunk
    finally:
        client.close()
    return json.loads(data.decode())


def session_cwd():
    cwd = hook_input.get("cwd")
    if isinstance(cwd, str) and cwd:
        return cwd
    try:
        with open(transcript_path, encoding="utf-8") as handle:
            meta = json.loads(handle.readline())
        cwd = meta.get("payload", {}).get("cwd")
        return cwd if isinstance(cwd, str) and cwd else None
    except Exception:
        return None


def herdr_sockets():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    paths = []
    for app in ("herdr", "herdr-dev"):
        root = os.path.join(base, app)
        paths.append(os.path.join(root, "herdr.sock"))
        paths.extend(sorted(glob.glob(os.path.join(root, "sessions", "*", "herdr.sock"))))
    return [path for path in paths if os.path.exists(path)]


def find_pane_by_cwd():
    # Only report when exactly one Codex pane across the local Herdr servers
    # runs in the session's directory; anything else could be the wrong pane.
    cwd = session_cwd()
    if not cwd:
        return None
    cwd = os.path.realpath(cwd)
    matches = []
    for path in herdr_sockets():
        try:
            panes = herdr_request(path, "pane.list", {})["result"]["panes"]
        except Exception:
            continue
        for pane in panes:
            pane_cwd = pane.get("foreground_cwd") or pane.get("cwd")
            if pane.get("agent") == "codex" and isinstance(pane_cwd, str) and os.path.realpath(pane_cwd) == cwd:
                matches.append((path, pane.get("pane_id")))
    if len(matches) != 1 or not matches[0][1]:
        return None
    return matches[0]


if agent_session_id and (not pane_id or not socket_path):
    found = find_pane_by_cwd()
    if found is None:
        raise SystemExit(0)
    socket_path, pane_id = found

if agent_session_id:
    params = {
        "pane_id": pane_id,
        "source": source,
        "agent": "codex",
        "seq": report_seq,
        "agent_session_id": agent_session_id,
    }
    if session_start_source:
        params["session_start_source"] = session_start_source
    request = {
        "id": request_id,
        "method": "pane.report_agent_session",
        "params": params,
    }
else:
    raise SystemExit(0)

try:
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(0.5)
    client.connect(socket_path)
    client.sendall((json.dumps(request) + "\n").encode())
    try:
        client.recv(4096)
    except Exception:
        pass
    client.close()
except Exception:
    pass
PY
