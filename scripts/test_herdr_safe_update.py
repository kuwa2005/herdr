#!/usr/bin/env python3
"""scripts/herdr-safe-update.sh with a fake herdr and a fake cargo.

Nothing here touches the real herdr server or ~/.local/bin: the bin dir, the
cargo target dir and the fake server state live in a temporary directory.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "herdr-safe-update.sh"

# A fake herdr. Its version is baked in; the "server" is a state directory.
FAKE_HERDR = textwrap.dedent(
    """\
    #!/usr/bin/env bash
    VERSION="__VERSION__"
    STATE="${FAKE_HERDR_STATE:?}"
    echo "$0 $*" >> "$STATE/calls"
    case "$1" in
      --version) echo "herdr $VERSION" ;;
      status)
        handoff="$(cat "$STATE/handoff" 2>/dev/null || echo true)"
        printf '{"server":{"version":"%s","capabilities":{"live_handoff":%s}}}\\n' \\
          "$(cat "$STATE/server_version")" "$handoff" ;;
      pane)
        n="$(cat "$STATE/panes")"
        python3 -c "import json,sys; print(json.dumps({'result':{'panes':[{'pane_id':str(i)} for i in range(int(sys.argv[1]))]}}))" "$n" ;;
      server)
        [[ "$2" == live-handoff ]] || exit 9
        exe="$4"; expected="$6"
        if [[ -e "$STATE/handoff_fails" ]]; then echo "handoff failed" >&2; exit 1; fi
        got="$("$exe" --version | awk '{print $2}')"
        [[ "$got" == "$expected" ]] || { echo "version mismatch" >&2; exit 1; }
        echo "$got" > "$STATE/server_version"
        if [[ -e "$STATE/lose_pane" ]]; then
          echo $(( $(cat "$STATE/panes") - 1 )) > "$STATE/panes"; rm -f "$STATE/lose_pane"
        fi ;;
      *) exit 9 ;;
    esac
    """
)


class SafeUpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.bin = base / "bin"
        self.state = base / "state"
        self.target = base / "target"
        self.tools = base / "tools"
        for d in (self.bin, self.state, self.tools):
            d.mkdir()
        self._fake_herdr(self.bin / "herdr", "1.0.0")
        for name in ("herdr-turns", "herdr_agent_turns.py", "herdr_turns_constraints.default.md"):
            (self.bin / name).write_text(f"old {name}\n", encoding="utf-8")
        (self.state / "server_version").write_text("1.0.0\n", encoding="utf-8")
        (self.state / "panes").write_text("3\n", encoding="utf-8")
        # The fake cargo "builds" a herdr that reports 2.0.0.
        new_source = base / "new-herdr"
        self._fake_herdr(new_source, "2.0.0")
        cargo = self.tools / "cargo"
        cargo.write_text(
            "#!/usr/bin/env bash\n"
            f'echo "cargo $*" >> "{self.state}/calls"\n'
            '[[ -e "$FAKE_HERDR_STATE/build_fails" ]] && exit 101\n'
            'mkdir -p "$CARGO_TARGET_DIR/release"\n'
            f'cp "{new_source}" "$CARGO_TARGET_DIR/release/herdr"\n',
            encoding="utf-8",
        )
        cargo.chmod(0o755)

    def _fake_herdr(self, path: Path, version: str) -> None:
        path.write_text(FAKE_HERDR.replace("__VERSION__", version), encoding="utf-8")
        path.chmod(0o755)

    def _run(self, *args: str, answers: str | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.update(
            {
                "FAKE_HERDR_STATE": str(self.state),
                "CARGO": str(self.tools / "cargo"),
                "CARGO_TARGET_DIR": str(self.target),
            }
        )
        if answers is not None:
            tty = Path(self._tmp.name) / "answers"
            tty.write_text(answers, encoding="utf-8")
            env["HERDR_SAFE_UPDATE_TTY"] = str(tty)
        return subprocess.run(
            ["bash", str(SCRIPT), "--bin-dir", str(self.bin), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )

    def _calls(self) -> str:
        path = self.state / "calls"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def _version(self) -> str:
        return subprocess.run(
            [str(self.bin / "herdr"), "--version"],
            capture_output=True,
            text=True,
            env={**os.environ, "FAKE_HERDR_STATE": str(self.state)},
        ).stdout.strip()

    def test_version_mismatch_warns_that_rollback_returns_the_installed_version(self) -> None:
        (self.state / "server_version").write_text("0.9.0\n", encoding="utf-8")
        proc = self._run("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("warning:", proc.stdout)
        self.assertIn("would come back as", proc.stdout)
        proc = self._run("--dry-run")
        (self.state / "server_version").write_text("1.0.0\n", encoding="utf-8")
        proc = self._run("--dry-run")
        self.assertNotIn("warning:", proc.stdout)

    def test_dry_run_changes_nothing(self) -> None:
        proc = self._run("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("live_handoff=true", proc.stdout)
        self.assertIn("panes:        3", proc.stdout)
        self.assertIn("herdr_agent_turns.py.1.0.0.bak", proc.stdout)
        self.assertIn("--expected-version <version of the new build>", proc.stdout)
        self.assertNotIn("cargo", self._calls())
        self.assertNotIn("live-handoff", self._calls())
        self.assertEqual(sorted(p.name for p in self.bin.iterdir()),
                         ["herdr", "herdr-turns", "herdr_agent_turns.py", "herdr_turns_constraints.default.md"])

    def test_update_with_yes(self) -> None:
        proc = self._run("--yes")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self._version(), "herdr 2.0.0")
        self.assertEqual((self.state / "server_version").read_text().strip(), "2.0.0")
        self.assertTrue((self.bin / "herdr.1.0.0.bak").exists())
        self.assertEqual((self.bin / "herdr-turns.1.0.0.bak").read_text(), "old herdr-turns\n")
        self.assertEqual(
            (self.bin / "herdr_agent_turns.py").read_bytes(),
            (ROOT / "scripts" / "herdr_agent_turns.py").read_bytes(),
        )
        self.assertIn(f"live-handoff --import-exe {self.bin / 'herdr'} --expected-version 2.0.0", self._calls())
        self.assertIn("updated to 2.0.0", proc.stdout)
        self.assertEqual(sorted(p.name for p in self.bin.glob("*.tmp")), [])

    def test_existing_backup_is_not_overwritten(self) -> None:
        (self.bin / "herdr-turns.1.0.0.bak").write_text("older backup\n", encoding="utf-8")
        proc = self._run("--yes")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual((self.bin / "herdr-turns.1.0.0.bak").read_text(), "older backup\n")
        self.assertEqual(len(list(self.bin.glob("herdr-turns.1.0.0.*.bak"))), 1)

    def test_failed_handoff_rolls_back(self) -> None:
        (self.state / "handoff_fails").touch()
        proc = self._run("--yes")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(self._version(), "herdr 1.0.0")
        self.assertEqual((self.bin / "herdr-turns").read_text(), "old herdr-turns\n")
        self.assertEqual((self.state / "server_version").read_text().strip(), "1.0.0")
        self.assertIn("rolled back", proc.stdout)

    def test_lost_pane_rolls_back_and_hands_back(self) -> None:
        (self.state / "lose_pane").touch()
        proc = self._run("--yes")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("panes went from 3 to 2", proc.stdout)
        self.assertEqual(self._version(), "herdr 1.0.0")
        # The new server had taken over: it is handed back to the restored binary.
        self.assertEqual((self.state / "server_version").read_text().strip(), "1.0.0")
        self.assertIn("--expected-version 1.0.0", self._calls())

    def test_failed_build_changes_nothing(self) -> None:
        (self.state / "build_fails").touch()
        proc = self._run("--yes")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("the build failed", proc.stderr)
        self.assertEqual(list(self.bin.glob("*.bak")), [])

    def test_no_live_handoff_is_refused_before_anything(self) -> None:
        (self.state / "handoff").write_text("false\n", encoding="utf-8")
        proc = self._run("--yes")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("live_handoff", proc.stderr)
        self.assertNotIn("cargo", self._calls())

    def test_each_step_asks_first(self) -> None:
        proc = self._run(answers="y\nn\n")  # build: yes, back up: no
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("cargo", self._calls())
        self.assertEqual(list(self.bin.glob("*.bak")), [])
        self.assertIn("stopped at your answer", proc.stderr)

    def test_declining_the_handoff_undoes_the_install(self) -> None:
        proc = self._run(answers="y\ny\ny\nn\n")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(self._version(), "herdr 1.0.0")
        self.assertNotIn("live-handoff", self._calls())

    def test_no_answer_source_refuses(self) -> None:
        proc = self._run(answers="")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--yes", proc.stderr)
        self.assertNotIn("cargo", self._calls())


if __name__ == "__main__":
    unittest.main()
