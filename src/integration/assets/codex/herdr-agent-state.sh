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
# Codex can run hooks in a shared app-server daemon that has no HERDR_*
# environment, or a stale copy from another pane. find_pane below trusts
# HERDR_PANE_ID only when this hook runs inside that pane's Codex.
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


SESSION_START_WINDOW_SECONDS = 600
WORKING_WAIT_SECONDS = 3.0


def iso_epoch(value):
    from datetime import datetime

    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def transcript_meta(path):
    """``(cwd, start_epoch)`` from a Codex transcript's session_meta line."""
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.loads(handle.readline()).get("payload", {})
    except Exception:
        return None, None
    cwd = payload.get("cwd")
    started = payload.get("timestamp")
    return (
        cwd if isinstance(cwd, str) and cwd else None,
        iso_epoch(started) if isinstance(started, str) else None,
    )


def transcript_for(session):
    home = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
    found = glob.glob(os.path.join(home, "sessions", "*", "*", "*", f"rollout-*-{session}.jsonl"))
    return found[0] if len(found) == 1 else None


# /proc where it exists (Linux); `ps` elsewhere (macOS, BSD). The root can be
# moved for tests, so the `ps` path is exercised on Linux too.
PROC_ROOT = os.environ.get("HERDR_HOOK_PROC_ROOT", "/proc")


def proc_stat(pid):
    """Fields after the command name in <proc>/<pid>/stat, or None."""
    try:
        with open(os.path.join(PROC_ROOT, str(pid), "stat"), encoding="utf-8") as handle:
            return handle.read().rsplit(")", 1)[1].split()
    except Exception:
        return None


def ps_field(pid, field):
    import subprocess

    try:
        out = subprocess.run(
            ["ps", "-o", f"{field}=", "-p", str(int(pid))],
            capture_output=True, text=True, timeout=2,
            env=dict(os.environ, LC_ALL="C", LANG="C"),
        )
    except Exception:
        return None
    value = out.stdout.strip()
    return value if out.returncode == 0 and value else None


def proc_start_epoch(pid):
    fields = proc_stat(pid)
    if fields:
        try:
            with open(os.path.join(PROC_ROOT, "stat"), encoding="utf-8") as handle:
                boot = next(int(line.split()[1]) for line in handle if line.startswith("btime "))
            return boot + int(fields[19]) / os.sysconf("SC_CLK_TCK")
        except Exception:
            return None
    started = ps_field(pid, "lstart")  # e.g. "Sat Dec 19 17:14:12 2026", local time
    try:
        return time.mktime(time.strptime(" ".join(started.split()), "%a %b %d %H:%M:%S %Y"))
    except Exception:
        return None


def parent_pid(pid):
    fields = proc_stat(pid)
    if fields:
        return int(fields[1])
    value = ps_field(pid, "ppid")
    return int(value) if value and value.isdigit() else None


def ancestor_pids():
    pids = set()
    pid = os.getpid()
    for _ in range(64):
        pid = parent_pid(pid)
        if pid is None or pid <= 1:
            break
        pids.add(pid)
    return pids


def herdr_sockets():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    paths = []
    for app in ("herdr", "herdr-dev"):
        root = os.path.join(base, app)
        paths.append(os.path.join(root, "herdr.sock"))
        paths.extend(sorted(glob.glob(os.path.join(root, "sessions", "*", "herdr.sock"))))
    if socket_path:
        paths.append(socket_path)
    unique = []
    for path in paths:
        if os.path.exists(path) and os.path.realpath(path) not in [os.path.realpath(p) for p in unique]:
            unique.append(path)
    return unique


def codex_processes(path, pane):
    info = herdr_request(path, "pane.process_info", {"pane_id": pane})["result"]["process_info"]
    return [
        proc for proc in info.get("foreground_processes") or []
        if proc.get("name") == "codex"
        or os.path.basename(str((proc.get("argv") or [""])[0])) == "codex"
    ]


def pane_info(path, pane):
    return herdr_request(path, "pane.get", {"pane_id": pane})["result"]["pane"]


def pane_runs_this_hook(path, pane):
    """The hook runs inside the pane's own Codex (e.g. ``codex --no-daemon``)."""
    try:
        ancestors = ancestor_pids()
        return any(proc.get("pid") in ancestors for proc in codex_processes(path, pane))
    except Exception:
        return False


def pane_matches_session(path, pane, cwd, started):
    """Strict match for a hook that does not run inside the pane: fail closed."""
    try:
        processes = [
            proc for proc in codex_processes(path, pane)
            if isinstance(proc.get("cwd"), str) and os.path.realpath(proc["cwd"]) == cwd
        ]
        if not processes:
            return False
        if any(agent_session_id in (proc.get("argv") or []) for proc in processes):
            return True  # `codex resume <this session>` in this pane
        process_starts = [proc_start_epoch(proc.get("pid")) for proc in processes]
        if started is None or not any(
            start is not None and start - 2 <= started <= start + SESSION_START_WINDOW_SECONDS
            for start in process_starts
        ):
            return False
        info = pane_info(path, pane)
        current = (info.get("agent_session") or {}).get("value")
        if current and current != agent_session_id:
            _, current_started = transcript_meta(transcript_for(current) or "")
            if current_started is None or current_started >= started:
                return False  # never replace a newer (or unknown) session
        deadline = time.monotonic() + WORKING_WAIT_SECONDS
        while info.get("agent_status") != "working":
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)
            info = pane_info(path, pane)
        return True
    except Exception:
        return False


def find_pane():
    """Return ``(socket, pane)`` for this session, or None when unsure."""
    if pane_id and socket_path and pane_runs_this_hook(socket_path, pane_id):
        return socket_path, pane_id
    # A shared daemon may hold no HERDR_* or a stale copy from another pane:
    # never trust it, match the session against every local Herdr pane.
    cwd, started = transcript_meta(transcript_path)
    cwd = cwd or hook_input.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return None
    cwd = os.path.realpath(cwd)
    matches = []
    for path in herdr_sockets():
        try:
            panes = herdr_request(path, "pane.list", {})["result"]["panes"]
        except Exception:
            continue
        for pane in panes:
            if pane.get("agent") == "codex" and pane.get("pane_id") and pane_matches_session(
                path, pane["pane_id"], cwd, started
            ):
                matches.append((path, pane["pane_id"]))
    return matches[0] if len(matches) == 1 else None


if not agent_session_id:
    raise SystemExit(0)
found = find_pane()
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
