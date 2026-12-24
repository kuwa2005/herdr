#!/usr/bin/env python3
"""Tests for scripts/herdr_agent_turns.py."""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import time
import tempfile
import unittest
from datetime import datetime
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from scripts import herdr_agent_turns as turns

_REAL_HERDR_RUN = turns.herdr_run
_NO_AGENT_WAIT = None


def _herdr_run_without_agent_wait(herdr, args, *a, **k):
    # Unit tests must not reach a real herdr server through the status-event
    # waits (prompt_and_wait, send_turn_ask_prompt). A test that patches
    # herdr_run itself replaces this guard; here "agent wait" fails like an
    # older herdr, so the callers fall back to their fixed (mocked) sleep.
    if list(args[:2]) == ["agent", "wait"]:
        raise turns.HerdrCommandError(
            "agent wait is not available in unit tests", returncode=2, stdout="", stderr=""
        )
    return _REAL_HERDR_RUN(herdr, args, *a, **k)


def setUpModule() -> None:  # noqa: N802 - unittest hook
    global _NO_AGENT_WAIT
    _NO_AGENT_WAIT = mock.patch.object(turns, "herdr_run", side_effect=_herdr_run_without_agent_wait)
    _NO_AGENT_WAIT.start()


def tearDownModule() -> None:  # noqa: N802 - unittest hook
    if _NO_AGENT_WAIT is not None:
        _NO_AGENT_WAIT.stop()


def isolate_nested_work_root(tmp: str):
    # Keep nested launcher tests independent of the host's /var/tmp mount.
    return mock.patch.object(
        turns, "Path", side_effect=lambda *parts: Path(tmp) if parts == ("/var/tmp",) else Path(*parts)
    )


class HerdrAgentTurnsTests(unittest.TestCase):
    def test_validate_turns_hard_cap(self) -> None:
        self.assertIsNone(turns.validate_turns(1))
        self.assertIsNone(turns.validate_turns(10))
        self.assertIsNotNone(turns.validate_turns(0))
        self.assertIsNotNone(turns.validate_turns(11))
        self.assertEqual(turns.MAX_TURNS, 10)

    def test_instruct_prompt_first_and_followup(self) -> None:
        notes = Path("/tmp/notes")
        first = turns.instruct_prompt(
            turn=1,
            turns=10,
            goal="evolve orchestration",
            workdir=Path("/repo"),
            notes_dir=notes,
            constraints=None,
            prev_review_path=None,
            prev_result_path=None,
        )
        self.assertIn("Turn 1/10 INSTRUCT", first)
        self.assertIn("director / planning", first)
        self.assertIn("TURN1_PLAN.md", first)
        self.assertIn("first turn", first.lower())

        follow = turns.instruct_prompt(
            turn=2,
            turns=10,
            goal="evolve orchestration",
            workdir=Path("/repo"),
            notes_dir=notes,
            constraints=None,
            prev_review_path=notes / "TURN1_REVIEW.md",
            prev_result_path=notes / "TURN1_RESULT.md",
        )
        self.assertIn("TURN1_REVIEW.md", follow)
        self.assertIn("TURN1_RESULT.md", follow)
        self.assertIn("STATUS: DONE", follow)

    def test_parse_task_pack_yaml_and_markdown(self) -> None:
        yaml_text = (
            "goal: |\n"
            "  Improve the orchestrator\n"
            "  with task packs\n"
            "acceptance: \"tests green\"\n"
        )
        goal, acc = turns.parse_task_pack_text(yaml_text)
        self.assertIn("Improve the orchestrator", goal)
        self.assertIn("with task packs", goal)
        self.assertEqual(acc, "tests green")

        md_text = (
            "# Goal\n\n"
            "Ship wave 3 step 3\n\n"
            "## Acceptance criteria\n\n"
            "- unit tests pass\n"
            "- resume restores hashes\n"
        )
        goal2, acc2 = turns.parse_task_pack_text(md_text)
        self.assertEqual(goal2, "Ship wave 3 step 3")
        self.assertIsNotNone(acc2)
        assert acc2 is not None
        self.assertIn("unit tests pass", acc2)
        self.assertIn("resume restores hashes", acc2)

        # YAML goal key wins over a later ## Goal heading.
        mixed = "goal: from-yaml\n\n## Goal\n\nfrom-md\n"
        g3, _a3 = turns.parse_task_pack_text(mixed)
        self.assertEqual(g3, "from-yaml")

        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "pack.yaml"
            pack.write_text("goal: packed-goal\nacceptance: |\n  A\n  B\n", encoding="utf-8")
            loaded_g, loaded_a = turns.load_task_pack(pack)
            self.assertEqual(loaded_g, "packed-goal")
            self.assertEqual(loaded_a, "A\nB")

            empty = Path(tmp) / "empty.yaml"
            empty.write_text("acceptance: only\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                turns.load_task_pack(empty)

    def test_goal_acceptance_cli_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            goal_file = root / "goal.txt"
            goal_file.write_text("from-goal-file\n", encoding="utf-8")
            acc_file = root / "acc.txt"
            acc_file.write_text("from-acceptance-file\n", encoding="utf-8")
            pack = root / "pack.md"
            pack.write_text(
                "## Goal\n\nfrom-pack\n\n## Acceptance\n\npack-acc\n",
                encoding="utf-8",
            )
            notes = root / "notes"
            notes.mkdir()

            # --goal beats --goal-file and --task-pack
            args = turns.build_parser().parse_args(
                [
                    "--goal",
                    "from-cli",
                    "--goal-file",
                    str(goal_file),
                    "--task-pack",
                    str(pack),
                    "--acceptance-file",
                    str(acc_file),
                    "--coder",
                    "c",
                    "--turns",
                    "1",
                    "--notes-dir",
                    str(notes),
                    "--dry-run",
                ]
            )
            turns.prepare_run_context(args)
            self.assertEqual(args.goal, "from-cli")
            self.assertEqual(args.acceptance, "from-acceptance-file")

            # --goal-file beats --task-pack goal; pack acceptance when no acc file
            args2 = turns.build_parser().parse_args(
                [
                    "--goal-file",
                    str(goal_file),
                    "--task-pack",
                    str(pack),
                    "--coder",
                    "c",
                    "--turns",
                    "1",
                    "--notes-dir",
                    str(notes),
                    "--dry-run",
                ]
            )
            turns.prepare_run_context(args2)
            self.assertEqual(args2.goal, "from-goal-file")
            self.assertEqual(args2.acceptance, "pack-acc")

            # task-pack alone
            args3 = turns.build_parser().parse_args(
                [
                    "--task-pack",
                    str(pack),
                    "--coder",
                    "c",
                    "--turns",
                    "1",
                    "--notes-dir",
                    str(notes),
                    "--dry-run",
                ]
            )
            turns.prepare_run_context(args3)
            self.assertEqual(args3.goal, "from-pack")
            self.assertEqual(args3.acceptance, "pack-acc")

    def test_goal_acceptance_persist_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            notes = root / "notes"
            notes.mkdir()
            goal_file = root / "goal.txt"
            goal_file.write_text("persist-goal\n", encoding="utf-8")
            acc_file = root / "acc.txt"
            acc_file.write_text("persist-acceptance\n", encoding="utf-8")
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: ok\n",
                encoding="utf-8",
            )
            turns.write_run_meta(
                notes,
                goal="persist-goal",
                workdir=root,
                max_turns=5,
                acceptance="persist-acceptance",
                goal_file=goal_file,
                acceptance_file=acc_file,
            )
            meta = turns.load_run_meta(notes)
            self.assertEqual(meta.get("goal"), "persist-goal")
            self.assertEqual(
                meta.get("goal_sha256"),
                turns.content_digest("persist-goal"),
            )
            self.assertEqual(meta.get("acceptance"), "persist-acceptance")
            self.assertEqual(
                meta.get("acceptance_sha256"),
                turns.content_digest("persist-acceptance"),
            )
            self.assertEqual(meta.get("goal_file"), str(goal_file.resolve()))
            self.assertEqual(
                meta.get("acceptance_file"), str(acc_file.resolve())
            )

            # Resume without CLI goal/files → re-read files
            args = turns.build_parser().parse_args(
                [
                    "--resume",
                    "--notes-dir",
                    str(notes),
                    "--turns",
                    "1",
                    "--coder",
                    "c",
                    "--dry-run",
                ]
            )
            turns.prepare_run_context(args)
            self.assertEqual(args.goal, "persist-goal")
            self.assertEqual(args.acceptance, "persist-acceptance")

            # Resume file-missing policy: fall back to meta text
            goal_file.unlink()
            acc_file.unlink()
            args2 = turns.build_parser().parse_args(
                [
                    "--resume",
                    "--notes-dir",
                    str(notes),
                    "--turns",
                    "1",
                    "--coder",
                    "c",
                    "--dry-run",
                ]
            )
            turns.prepare_run_context(args2)
            self.assertEqual(args2.goal, "persist-goal")
            self.assertEqual(args2.acceptance, "persist-acceptance")

    def test_instruct_and_review_include_acceptance(self) -> None:
        notes = Path("/tmp/notes")
        acceptance = "all new tests green\nno src/ edits"
        instruct = turns.instruct_prompt(
            turn=1,
            turns=2,
            goal="task-pack goal",
            workdir=Path("/repo"),
            notes_dir=notes,
            constraints=None,
            prev_review_path=None,
            prev_result_path=None,
            acceptance=acceptance,
        )
        self.assertIn("Acceptance criteria:", instruct)
        self.assertIn("all new tests green", instruct)
        self.assertIn("Align PLAN DONE_WHEN", instruct)

        review = turns.review_prompt(
            turn=1,
            turns=2,
            goal="task-pack goal",
            workdir=Path("/repo"),
            notes_dir=notes,
            acceptance=acceptance,
        )
        self.assertIn("Acceptance criteria:", review)
        self.assertIn("all new tests green", review)
        self.assertIn("Use acceptance criteria together with DONE_WHEN", review)

        bare = turns.instruct_prompt(
            turn=1,
            turns=1,
            goal="g",
            workdir=Path("/repo"),
            notes_dir=notes,
            constraints=None,
            prev_review_path=None,
            prev_result_path=None,
            acceptance=None,
        )
        self.assertNotIn("Acceptance criteria:", bare)

    def test_fix_and_review_prompts(self) -> None:
        notes = Path("/tmp/notes")
        fix = turns.fix_prompt(
            turn=1,
            turns=3,
            goal="goal",
            workdir=Path("/repo"),
            notes_dir=notes,
            constraints=None,
        )
        review = turns.review_prompt(
            turn=1,
            turns=3,
            goal="goal",
            workdir=Path("/repo"),
            notes_dir=notes,
            diff_summary=None,
        )
        apply = turns.apply_prompt(turn=1, turns=3, notes_dir=notes)
        self.assertIn("TURN1_PLAN.md", fix)
        self.assertIn("TURN1_RESULT.md", fix)
        self.assertIn("DONE:", fix)
        self.assertIn("FILES:", fix)
        self.assertIn("Do not commit.", fix)
        self.assertIn("concrete command or check", fix)
        self.assertIn("looks good", fix)
        self.assertIn("manual review", fix)
        self.assertIn("should work", fix)
        self.assertIn("run the relevant test/check", fix)
        self.assertIn("before writing", fix)
        self.assertIn("VERDICT: APPROVE|REVISE|DONE|ESCALATE", review)
        self.assertIn("ESCALATE: human owner judgment is required", review)
        self.assertIn("DONE_WHEN", review)
        self.assertIn("prefer REVISE", review)
        self.assertIn("_(pending)_", review)
        self.assertIn("concrete command or check", review)
        self.assertIn("git diff", review)
        self.assertIn("DONE and FILES", review)
        self.assertIn("IMPROVE:", review)
        self.assertIn("EFFECT:", review)
        self.assertIn("Do not edit repository source files", review)
        self.assertIn("TURN1_REVIEW.md", apply)
        self.assertNotIn(turns.DIFF_SUMMARY_HEADER, review)

    def test_collect_workdir_diff_summary(self) -> None:
        workdir = Path("/repo")

        def _ok(args: list[str], **_kwargs: object) -> mock.Mock:
            out = mock.Mock()
            out.returncode = 0
            if args[-1] == "--stat":
                out.stdout = " scripts/a.py | 2 +-\n 1 file changed\n"
            else:
                out.stdout = "M\tscripts/a.py\n"
            out.stderr = ""
            return out

        summary = turns.collect_workdir_diff_summary(workdir, runner=_ok)
        self.assertIsNotNone(summary)
        assert summary is not None
        self.assertIn("scripts/a.py", summary)
        self.assertIn("1 file changed", summary)
        self.assertIn("M\tscripts/a.py", summary)

        prompt = turns.review_prompt(
            turn=1,
            turns=2,
            goal="g",
            workdir=workdir,
            notes_dir=Path("/tmp/notes"),
            diff_summary=summary,
        )
        self.assertTrue(prompt.startswith(turns.DIFF_SUMMARY_HEADER))
        self.assertIn("scripts/a.py", prompt)
        self.assertIn("Turn 1/2 REVIEW", prompt)

        def _fail(*_a: object, **_k: object) -> mock.Mock:
            out = mock.Mock()
            out.returncode = 128
            out.stdout = ""
            out.stderr = "not a git repository"
            return out

        self.assertIsNone(
            turns.collect_workdir_diff_summary(workdir, runner=_fail)
        )
        self.assertIsNone(
            turns.collect_workdir_diff_summary(
                workdir,
                runner=mock.Mock(side_effect=FileNotFoundError("git")),
            )
        )

        def _empty(*_a: object, **_k: object) -> mock.Mock:
            out = mock.Mock()
            out.returncode = 0
            out.stdout = "  \n"
            out.stderr = ""
            return out

        self.assertIsNone(
            turns.collect_workdir_diff_summary(workdir, runner=_empty)
        )
        self.assertNotIn(
            turns.DIFF_SUMMARY_HEADER,
            turns.review_prompt(
                turn=1,
                turns=1,
                goal="g",
                workdir=workdir,
                notes_dir=Path("/n"),
                diff_summary=None,
            ),
        )

        def _long(*_a: object, **_k: object) -> mock.Mock:
            out = mock.Mock()
            out.returncode = 0
            out.stdout = "x" * 500
            out.stderr = ""
            return out

        truncated = turns.collect_workdir_diff_summary(
            workdir, max_chars=40, runner=_long
        )
        self.assertIsNotNone(truncated)
        assert truncated is not None
        self.assertLessEqual(len(truncated), 40)
        self.assertTrue(truncated.endswith("… (truncated)"))

    def test_collect_turn_review_pack_and_review_prompt(self) -> None:
        workdir = Path("/repo")
        notes = Path("/tmp/notes")

        def _git_runner(args: list[str], **_kwargs: object) -> mock.Mock:
            out = mock.Mock()
            out.returncode = 0
            out.stderr = ""
            joined = " ".join(args)
            if args[-1] == "--short" or "status" in args:
                out.stdout = " M scripts/a.py\n?? new.txt\n"
            elif args[-1] == "--stat":
                out.stdout = " scripts/a.py | 2 +-\n 1 file changed\n"
            elif args[-1] == "--name-status":
                out.stdout = "M\tscripts/a.py\n"
            elif joined == "git diff" or args == ["git", "diff"]:
                out.stdout = "diff --git a/scripts/a.py b/scripts/a.py\n+" + (
                    "x" * 200
                )
            else:
                out.stdout = ""
            return out

        pack = turns.collect_turn_review_pack(
            workdir,
            max_diff_chars=80,
            runner=_git_runner,
        )
        self.assertIn("## git status --short", pack)
        self.assertIn("scripts/a.py", pack)
        self.assertIn("## diff summary (stat / name-status)", pack)
        self.assertIn("1 file changed", pack)
        self.assertIn("## git diff (truncated)", pack)
        self.assertIn("… (truncated)", pack)
        self.assertNotIn("## test_command", pack)

        def _test_ok(cmd: str, **_kwargs: object) -> mock.Mock:
            self.assertEqual(cmd, "echo ok")
            out = mock.Mock()
            out.returncode = 0
            out.stdout = "ok\n"
            out.stderr = ""
            return out

        pack_ok = turns.collect_turn_review_pack(
            workdir,
            test_command="echo ok",
            runner=_git_runner,
            test_runner=_test_ok,
        )
        self.assertIn("## test_command", pack_ok)
        self.assertIn("$ echo ok", pack_ok)
        self.assertIn("exit_code: 0", pack_ok)
        self.assertIn("ok", pack_ok)

        def _test_fail(cmd: str, **_kwargs: object) -> mock.Mock:
            out = mock.Mock()
            out.returncode = 7
            out.stdout = "boom\n"
            out.stderr = "err detail\n"
            return out

        pack_fail = turns.collect_turn_review_pack(
            workdir,
            test_command="false",
            runner=_git_runner,
            test_runner=_test_fail,
        )
        self.assertIn("exit_code: 7", pack_fail)
        self.assertIn("boom", pack_fail)
        self.assertIn("err detail", pack_fail)

        def _status_fail(*_a: object, **_k: object) -> mock.Mock:
            out = mock.Mock()
            out.returncode = 128
            out.stdout = ""
            out.stderr = "fatal"
            return out

        pack_bad_status = turns.collect_turn_review_pack(
            workdir,
            runner=_git_runner,
            status_runner=_status_fail,
        )
        self.assertIn("(unavailable)", pack_bad_status)

        state_path = notes / "TURN1_STATE.txt"
        prompt = turns.review_prompt(
            turn=1,
            turns=2,
            goal="g",
            workdir=workdir,
            notes_dir=notes,
            state_pack=pack_ok,
            state_path=state_path,
        )
        self.assertIn(str(state_path), prompt)
        self.assertIn(turns.STATE_PACK_HEADER, prompt)
        self.assertIn("exit_code: 0", prompt)
        self.assertIn("scripts/a.py", prompt)
        self.assertIn("Turn 1/2 REVIEW", prompt)
        # Unified pack replaces legacy DIFF_SUMMARY_HEADER double-inject.
        self.assertNotIn(turns.DIFF_SUMMARY_HEADER, prompt)

        truncated_pack = turns.collect_turn_review_pack(
            workdir,
            max_pack_chars=60,
            runner=_git_runner,
        )
        self.assertLessEqual(len(truncated_pack), 60)
        self.assertTrue(truncated_pack.endswith("… (truncated)"))

    def test_write_turn_state_pack(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            path = turns.write_turn_state_pack(notes, 3, "hello pack")
            self.assertEqual(path, notes / "TURN3_STATE.txt")
            self.assertEqual(
                path.read_text(encoding="utf-8"), "hello pack\n"
            )

    def test_test_command_persist_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            notes.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: ok\n",
                encoding="utf-8",
            )
            turns.write_run_meta(
                notes,
                goal="from-run-json",
                workdir=Path(tmp),
                max_turns=5,
                test_command="python3 -m unittest scripts.test_herdr_agent_turns -q",
            )
            meta = turns.load_run_meta(notes)
            self.assertEqual(
                meta.get("test_command"),
                "python3 -m unittest scripts.test_herdr_agent_turns -q",
            )
            args = turns.build_parser().parse_args(
                [
                    "--resume",
                    "--notes-dir",
                    str(notes),
                    "--turns",
                    "1",
                    "--coder",
                    "c",
                    "--dry-run",
                ]
            )
            turns.prepare_run_context(args)
            self.assertEqual(
                args.test_command,
                "python3 -m unittest scripts.test_herdr_agent_turns -q",
            )

            # CLI --test-command overrides run.json on resume.
            args2 = turns.build_parser().parse_args(
                [
                    "--resume",
                    "--notes-dir",
                    str(notes),
                    "--turns",
                    "1",
                    "--coder",
                    "c",
                    "--test-command",
                    "echo cli-wins",
                    "--dry-run",
                ]
            )
            turns.prepare_run_context(args2)
            self.assertEqual(args2.test_command, "echo cli-wins")

    def test_dry_run_writes_turn_state_pack(self) -> None:
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "state-pack-dry",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--dry-run",
                    ]
                )
            out = buf.getvalue()
            self.assertEqual(code, 0)
            state = notes / "TURN1_STATE.txt"
            self.assertTrue(state.is_file())
            pack_text = state.read_text(encoding="utf-8")
            self.assertIn("## git status --short", pack_text)
            self.assertIn(str(state), out)
            self.assertIn(turns.STATE_PACK_HEADER, out)
            self.assertNotIn(turns.DIFF_SUMMARY_HEADER, out)
            meta = turns.load_run_meta(notes)
            self.assertNotIn("test_command", meta)

            # With --test-command, run.json stores it and STATE includes section.
            notes2 = Path(tmp) / "notes2"
            notes2.mkdir()
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                code2 = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "state-pack-test-cmd",
                        "--notes-dir",
                        str(notes2),
                        "--workdir",
                        str(work),
                        "--test-command",
                        "echo pack-test",
                        "--dry-run",
                    ]
                )
            self.assertEqual(code2, 0)
            meta2 = turns.load_run_meta(notes2)
            self.assertEqual(meta2.get("test_command"), "echo pack-test")
            state2 = (notes2 / "TURN1_STATE.txt").read_text(encoding="utf-8")
            self.assertIn("## test_command", state2)
            self.assertIn("exit_code:", state2)

    def test_is_skeleton_verified(self) -> None:
        self.assertTrue(turns.is_skeleton_verified(None))
        self.assertTrue(turns.is_skeleton_verified(""))
        self.assertTrue(turns.is_skeleton_verified("_(pending)_"))
        self.assertTrue(turns.is_skeleton_verified("looks good"))
        self.assertTrue(turns.is_skeleton_verified("manual review"))
        self.assertTrue(turns.is_skeleton_verified("should work"))
        self.assertFalse(
            turns.is_skeleton_verified(
                "python3 -m unittest scripts.test_herdr_agent_turns -q"
            )
        )
        self.assertFalse(turns.is_skeleton_verified("just check"))

    def test_normalize_plan_task_and_stall(self) -> None:
        self.assertEqual(turns.normalize_plan_task("  Add Tests. "), "add tests")
        self.assertEqual(turns.normalize_plan_task("ADD   tests!"), "add tests")
        self.assertEqual(turns.normalize_plan_task("add tests"), "add tests")
        self.assertEqual(turns.normalize_plan_task(None), "")
        self.assertEqual(turns.normalize_plan_task("  "), "")

        prev = (
            "STATUS: CONTINUE\n"
            "TASK: add tests\n"
            "DONE_WHEN: green\n"
            "OUT_OF_SCOPE: none\n"
        )
        same = (
            "STATUS: CONTINUE\n"
            "TASK:  Add tests.\n"
            "DONE_WHEN: still green\n"
            "OUT_OF_SCOPE: docs\n"
        )
        different = (
            "STATUS: CONTINUE\n"
            "TASK: wire stall detection\n"
            "DONE_WHEN: unit tests\n"
        )
        self.assertTrue(turns.plan_tasks_stall(same, prev))
        self.assertFalse(turns.plan_tasks_stall(different, prev))
        self.assertFalse(turns.plan_tasks_stall(None, prev))
        self.assertFalse(turns.plan_tasks_stall(same, None))
        # Empty / missing TASK must not stall.
        self.assertFalse(
            turns.plan_tasks_stall(
                "STATUS: CONTINUE\nDONE_WHEN: x\n",
                "STATUS: CONTINUE\nDONE_WHEN: y\n",
            )
        )
        # DONE/STOP/ESCALATE current plans are not stall candidates.
        self.assertFalse(
            turns.plan_tasks_stall(
                "STATUS: DONE\nTASK: add tests\n",
                prev,
            )
        )
        self.assertFalse(
            turns.plan_tasks_stall(
                "STATUS: ESCALATE\nTASK: add tests\nreason: pick A\n",
                prev,
            )
        )

    def test_stall_repeated_task_dry_run(self) -> None:
        """Turn 2 same TASK as turn 1 → stop before FIX, write NEEDS_OWNER."""
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            (notes / "TURN1_PLAN.md").write_text(
                "STATUS: CONTINUE\n"
                "TASK: add tests\n"
                "DONE_WHEN: green\n"
                "OUT_OF_SCOPE: none\n",
                encoding="utf-8",
            )
            (notes / "TURN1_RESULT.md").write_text(
                "DONE: first pass\n"
                "VERIFIED: python3 -m unittest scripts.test_herdr_agent_turns -q\n"
                "FILES: none\n",
                encoding="utf-8",
            )
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: partial\n",
                encoding="utf-8",
            )
            # Pre-seed turn 2 plan so dry-run does not overwrite it.
            (notes / "TURN2_PLAN.md").write_text(
                "STATUS: CONTINUE\n"
                "TASK:  Add tests.\n"
                "DONE_WHEN: green\n"
                "OUT_OF_SCOPE: none\n",
                encoding="utf-8",
            )
            turns.write_run_meta(
                notes, goal="stall-demo", workdir=work, max_turns=5
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--resume",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--turns",
                        "1",
                        "--dry-run",
                    ]
                )
            out = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertIn("======== TURN 2/2: instruct ========", out)
            self.assertNotIn("======== TURN 2/2: fix ========", out)
            needs = notes / "NEEDS_OWNER.md"
            self.assertTrue(needs.exists())
            needs_text = needs.read_text(encoding="utf-8")
            self.assertIn("repeated TASK", needs_text)
            self.assertIn("add tests", needs_text.lower())
            self.assertFalse((notes / "COMPLETE.md").exists())
            summary = (notes / "SUMMARY.md").read_text(encoding="utf-8")
            self.assertIn("stall: repeated TASK", summary)
            self.assertIn("repeated TASK at turn 2", summary)

    def test_result_has_weak_verified_gate(self) -> None:
        self.assertTrue(
            turns.result_has_weak_verified(
                "DONE: changed x\nVERIFIED: looks good\nFILES: none\n"
            )
        )
        self.assertTrue(turns.result_has_weak_verified(None))
        self.assertTrue(
            turns.result_has_weak_verified("# Turn 1 result\n\n_(pending)_\n")
        )
        self.assertTrue(
            turns.result_has_weak_verified(
                "DONE: changed x\nVERIFIED: _(pending)_\nFILES: a.py\n"
            )
        )
        self.assertFalse(
            turns.result_has_weak_verified(
                "DONE: changed x\n"
                "VERIFIED: python3 -m unittest scripts.test_herdr_agent_turns -q\n"
                "FILES: a.py\n"
            )
        )
        reask = turns.weak_verified_reprompt(
            turn=2, turns=5, notes_dir=Path("/tmp/notes")
        )
        self.assertIn("weak VERIFIED re-ask", reask)
        self.assertIn("TURN2_RESULT.md", reask)
        self.assertIn("TURN2_PLAN.md", reask)
        self.assertIn("Do not commit", reask)

    def test_weak_verified_soft_gate_dry_run(self) -> None:
        """Post-FIX gate: weak → one re-ask; still weak → review note; strong → skip."""
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()

            # Default skeleton RESULT is weak → re-ask + review note.
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "soft-gate-weak",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--dry-run",
                    ]
                )
            out = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertIn("fix (weak VERIFIED re-ask)", out)
            self.assertIn("weak VERIFIED re-ask", out)
            self.assertIn(turns.WEAK_VERIFIED_REVIEW_NOTE, out)
            summary = (notes / "SUMMARY.md").read_text(encoding="utf-8")
            self.assertIn("weak-verified: re-asked once", summary)
            self.assertIn("weak-verified: still weak after re-ask", summary)

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            # Pre-write strong VERIFIED so write_skeleton does not overwrite.
            (notes / "TURN1_RESULT.md").write_text(
                "DONE: implemented gate\n"
                "VERIFIED: python3 -m unittest scripts.test_herdr_agent_turns -q\n"
                "FILES: scripts/herdr_agent_turns.py\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "soft-gate-strong",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--dry-run",
                    ]
                )
            out = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertNotIn("fix (weak VERIFIED re-ask)", out)
            self.assertNotIn(turns.WEAK_VERIFIED_REVIEW_NOTE, out)
            summary = (notes / "SUMMARY.md").read_text(encoding="utf-8")
            self.assertNotIn("weak-verified:", summary)

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            (notes / "TURN1_RESULT.md").write_text(
                "DONE: something\nVERIFIED: looks good\nFILES: none\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "soft-gate-vague",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--dry-run",
                    ]
                )
            out = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertIn("fix (weak VERIFIED re-ask)", out)
            # Still looks good after dry-run re-ask (file unchanged) → note.
            self.assertIn(turns.WEAK_VERIFIED_REVIEW_NOTE, out)

    def test_parse_verdict_and_plan_stop(self) -> None:
        self.assertEqual(
            turns.parse_verdict("# r\n\nVERDICT: REVISE\n\nfix X\n"),
            "REVISE",
        )
        self.assertEqual(turns.parse_verdict("verdict: done\n"), "DONE")
        self.assertEqual(turns.parse_verdict("VERDICT: ESCALATE\n"), "ESCALATE")
        self.assertEqual(turns.parse_verdict("verdict: escalate\n"), "ESCALATE")
        self.assertIsNone(turns.parse_verdict("no verdict here"))
        self.assertTrue(turns.parse_plan_stop("STATUS: DONE\nreason: ok\n"))
        self.assertTrue(turns.parse_plan_stop("PLAN: STOP\n"))
        self.assertFalse(turns.parse_plan_stop("STATUS: CONTINUE\n"))
        self.assertFalse(turns.parse_plan_stop("STATUS: ESCALATE\n"))
        self.assertTrue(turns.parse_plan_escalate("STATUS: ESCALATE\nreason: pick A/B\n"))
        self.assertTrue(turns.parse_plan_escalate("PLAN: escalate\n"))
        self.assertFalse(turns.parse_plan_escalate("STATUS: CONTINUE\n"))

    def test_resolve_review_verdict(self) -> None:
        explicit, notes = turns.resolve_review_verdict(
            "VERDICT: ESCALATE\nIMPROVE: none\n"
        )
        self.assertEqual(explicit, "ESCALATE")
        self.assertEqual(notes, [])

        owner_ask, owner_notes = turns.resolve_review_verdict(
            "Looks stuck.\nNeeds owner decision between approach A and B.\n"
        )
        self.assertEqual(owner_ask, "ESCALATE")
        self.assertTrue(any("ESCALATE" in n for n in owner_notes))

        needs_decision, nd_notes = turns.resolve_review_verdict(
            "STATUS: Needs decision\nWhich approach should the owner pick?\n"
        )
        self.assertEqual(needs_decision, "ESCALATE")
        self.assertTrue(nd_notes)

        # Missing VERDICT with neutral text falls back to APPROVE (legacy safe default).
        neutral, neutral_notes = turns.resolve_review_verdict(
            "Looks fine overall.\nIMPROVE: none\nEFFECT: yes - small polish\n"
        )
        self.assertEqual(neutral, "APPROVE")
        self.assertTrue(any("APPROVE" in n for n in neutral_notes))

        empty, empty_notes = turns.resolve_review_verdict(None)
        self.assertEqual(empty, "APPROVE")
        self.assertTrue(any("APPROVE" in n for n in empty_notes))

    def test_write_needs_owner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            path = turns.write_needs_owner(
                notes,
                goal="harden turns",
                turn=2,
                why="Reviewer asked for owner decision on A vs B.",
            )
            self.assertEqual(path, notes / "NEEDS_OWNER.md")
            text = path.read_text(encoding="utf-8")
            self.assertIn("## Goal", text)
            self.assertIn("harden turns", text)
            self.assertIn("## Turn", text)
            self.assertIn("2", text)
            self.assertIn("## Why", text)
            self.assertIn("owner decision", text)
            self.assertIn("## How to resume", text)
            self.assertIn("--resume", text)
            self.assertIn("OWNER_REPLY.md", text)
            self.assertIn("--owner-reply", text)

    def test_should_write_complete_and_write_complete_md(self) -> None:
        self.assertTrue(
            turns.should_write_complete(final_verdict="DONE")
        )
        self.assertTrue(
            turns.should_write_complete(plan_status="DONE")
        )
        self.assertFalse(
            turns.should_write_complete(final_verdict="STOP")
        )
        self.assertTrue(
            turns.should_write_complete(
                final_verdict="STOP",
                evidence_texts=("VERDICT: STOP\nEFFECT: goal met\n",),
            )
        )
        self.assertFalse(
            turns.should_write_complete(final_verdict="ESCALATE")
        )
        self.assertFalse(turns.should_write_complete())
        self.assertEqual(turns.parse_plan_stop_kind("STATUS: DONE\n"), "DONE")
        self.assertEqual(turns.parse_plan_stop_kind("PLAN: STOP\n"), "STOP")
        self.assertIsNone(turns.parse_plan_stop_kind("STATUS: CONTINUE\n"))

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            report = Path(tmp) / "自己改善20260101120000.md"
            path = turns.write_complete_md(
                notes,
                goal="ship complete marker",
                turn=2,
                stop_reason="reviewer verdict DONE at turn 2",
                final_verdict="DONE",
                summary_path=notes / "SUMMARY.md",
                report_path=report,
            )
            self.assertEqual(path, notes / "COMPLETE.md")
            text = path.read_text(encoding="utf-8")
            self.assertIn("## Goal", text)
            self.assertIn("ship complete marker", text)
            self.assertIn("## Outcome", text)
            self.assertIn("DONE", text)
            self.assertIn("## Artifacts", text)
            self.assertIn("SUMMARY.md", text)
            self.assertIn(str(report), text)
            self.assertIn("## Next steps", text)

    def test_resolve_notify_webhook_cli_over_env(self) -> None:
        args = turns.build_parser().parse_args(
            ["--goal", "g", "--coder", "c", "--notify-webhook", "https://cli.example/hook"]
        )
        with mock.patch.dict(
            os.environ,
            {turns.NOTIFY_WEBHOOK_ENV: "https://env.example/hook"},
            clear=False,
        ):
            self.assertEqual(
                turns.resolve_notify_webhook(args),
                "https://cli.example/hook",
            )
        args_env = turns.build_parser().parse_args(
            ["--goal", "g", "--coder", "c"]
        )
        with mock.patch.dict(
            os.environ,
            {turns.NOTIFY_WEBHOOK_ENV: "https://env.example/hook"},
            clear=False,
        ):
            self.assertEqual(
                turns.resolve_notify_webhook(args_env),
                "https://env.example/hook",
            )
        with mock.patch.dict(os.environ, {}, clear=True):
            # Ensure env key absent
            os.environ.pop(turns.NOTIFY_WEBHOOK_ENV, None)
            self.assertIsNone(turns.resolve_notify_webhook(args_env))

    def test_notify_webhook_events_and_failures(self) -> None:
        import io
        from contextlib import redirect_stdout
        import urllib.error

        def _run_done(notes: Path, work: Path, extra: list[str]) -> tuple[int, str]:
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: DONE\nIMPROVE: none\nEFFECT: yes - overall goal is met\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "hook-complete",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--dry-run",
                        *extra,
                    ]
                )
            return code, buf.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            captured: list[object] = []

            def fake_urlopen(req: object, timeout: float = 0):
                captured.append((req, timeout))
                return mock.MagicMock(
                    __enter__=mock.Mock(return_value=mock.Mock()),
                    __exit__=mock.Mock(return_value=False),
                )

            with mock.patch.object(
                turns.urllib.request, "urlopen", side_effect=fake_urlopen
            ):
                code, _out = _run_done(
                    notes,
                    work,
                    ["--notify-webhook", "https://hooks.example/turns"],
                )
            self.assertEqual(code, 0)
            self.assertEqual(len(captured), 1)
            req, timeout = captured[0]
            self.assertEqual(timeout, turns.NOTIFY_WEBHOOK_TIMEOUT_S)
            self.assertEqual(req.full_url, "https://hooks.example/turns")
            body = json.loads(req.data.decode("utf-8"))
            self.assertEqual(body["event"], "complete")
            self.assertEqual(body["goal"], "hook-complete")
            self.assertEqual(body["verdict"], "DONE")
            self.assertEqual(body["notes_dir"], str(notes.resolve()))
            self.assertEqual(body["workdir"], str(work.resolve()))
            meta = turns.load_run_meta(notes)
            self.assertEqual(
                meta.get("notify_webhook"), "https://hooks.example/turns"
            )

        # No URL → urlopen not called
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            with mock.patch.object(
                turns.urllib.request, "urlopen", side_effect=AssertionError("no call")
            ):
                code, _out = _run_done(notes, work, [])
            self.assertEqual(code, 0)

        # ESCALATE → event=escalate
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: ESCALATE\nIMPROVE: none\nEFFECT: blocked\n",
                encoding="utf-8",
            )
            captured = []

            def fake_urlopen2(req: object, timeout: float = 0):
                captured.append(req)
                return mock.MagicMock(
                    __enter__=mock.Mock(return_value=mock.Mock()),
                    __exit__=mock.Mock(return_value=False),
                )

            with mock.patch.object(
                turns.urllib.request, "urlopen", side_effect=fake_urlopen2
            ):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = turns.main(
                        [
                            "--from-here",
                            "--turns",
                            "1",
                            "--goal",
                            "hook-escalate",
                            "--notes-dir",
                            str(notes),
                            "--workdir",
                            str(work),
                            "--notify-webhook",
                            "https://hooks.example/esc",
                            "--dry-run",
                        ]
                    )
            self.assertEqual(code, 0)
            self.assertEqual(len(captured), 1)
            body = json.loads(captured[0].data.decode("utf-8"))
            self.assertEqual(body["event"], "escalate")
            self.assertEqual(body["verdict"], "ESCALATE")

        # stall → event=stop (NEEDS_OWNER still written)
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            (notes / "TURN1_PLAN.md").write_text(
                "STATUS: CONTINUE\nTASK: add tests\nDONE_WHEN: green\n"
                "OUT_OF_SCOPE: none\n",
                encoding="utf-8",
            )
            (notes / "TURN1_RESULT.md").write_text(
                "DONE: first\nVERIFIED: python3 -m unittest -q\nFILES: none\n",
                encoding="utf-8",
            )
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: ok\n",
                encoding="utf-8",
            )
            (notes / "TURN2_PLAN.md").write_text(
                "STATUS: CONTINUE\nTASK:  Add tests.\nDONE_WHEN: green\n"
                "OUT_OF_SCOPE: none\n",
                encoding="utf-8",
            )
            turns.write_run_meta(
                notes, goal="hook-stall", workdir=work, max_turns=5
            )
            captured = []

            def fake_urlopen3(req: object, timeout: float = 0):
                captured.append(req)
                return mock.MagicMock(
                    __enter__=mock.Mock(return_value=mock.Mock()),
                    __exit__=mock.Mock(return_value=False),
                )

            with mock.patch.object(
                turns.urllib.request, "urlopen", side_effect=fake_urlopen3
            ):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = turns.main(
                        [
                            "--from-here",
                            "--resume",
                            "--notes-dir",
                            str(notes),
                            "--workdir",
                            str(work),
                            "--turns",
                            "1",
                            "--notify-webhook",
                            "https://hooks.example/stall",
                            "--dry-run",
                        ]
                    )
            self.assertEqual(code, 0)
            self.assertTrue((notes / "NEEDS_OWNER.md").exists())
            self.assertEqual(len(captured), 1)
            body = json.loads(captured[0].data.decode("utf-8"))
            self.assertEqual(body["event"], "stop")
            self.assertIn("repeated TASK", body.get("stop_reason") or "")

        # urlopen failure → warning, exit 0
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            with mock.patch.object(
                turns.urllib.request,
                "urlopen",
                side_effect=urllib.error.URLError("down"),
            ):
                code, out = _run_done(
                    notes,
                    work,
                    ["--notify-webhook", "https://hooks.example/fail"],
                )
            self.assertEqual(code, 0)
            self.assertIn("warning: notify webhook failed", out)
            self.assertTrue((notes / "COMPLETE.md").exists())

    def test_notify_webhook_persist_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            notes.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: ok\n",
                encoding="utf-8",
            )
            turns.write_run_meta(
                notes,
                goal="hook-resume",
                workdir=Path(tmp),
                max_turns=5,
                notify_webhook="https://hooks.example/saved",
            )
            args = turns.build_parser().parse_args(
                [
                    "--resume",
                    "--notes-dir",
                    str(notes),
                    "--turns",
                    "1",
                    "--coder",
                    "c",
                    "--dry-run",
                ]
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(turns.NOTIFY_WEBHOOK_ENV, None)
                turns.prepare_run_context(args)
            self.assertEqual(
                args.notify_webhook, "https://hooks.example/saved"
            )

    def test_dry_run_verdict_done_writes_complete(self) -> None:
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: DONE\n"
                "IMPROVE: none\n"
                "EFFECT: yes - overall goal is met\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "complete-via-done",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--dry-run",
                    ]
                )
            self.assertEqual(code, 0)
            complete = notes / "COMPLETE.md"
            self.assertTrue(complete.is_file())
            text = complete.read_text(encoding="utf-8")
            self.assertIn("complete-via-done", text)
            self.assertIn("SUMMARY.md", text)
            self.assertIn("DONE", text)
            self.assertFalse((notes / "NEEDS_OWNER.md").exists())

    def test_dry_run_planner_done_writes_complete(self) -> None:
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            (notes / "TURN1_PLAN.md").write_text(
                "STATUS: DONE\n"
                "TASK: none\n"
                "DONE_WHEN: n/a\n"
                "OUT_OF_SCOPE: none\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "planner-already-done",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--dry-run",
                    ]
                )
            out = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertNotIn("======== TURN 1/1: fix ========", out)
            complete = notes / "COMPLETE.md"
            self.assertTrue(complete.is_file())
            self.assertIn(
                "planner-already-done",
                complete.read_text(encoding="utf-8"),
            )
            self.assertFalse((notes / "NEEDS_OWNER.md").exists())

    def test_dry_run_escalate_no_complete(self) -> None:
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: ESCALATE\n"
                "IMPROVE: none\n"
                "EFFECT: blocked - needs owner decision\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "escalate-no-complete",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--dry-run",
                    ]
                )
            self.assertEqual(code, 0)
            self.assertFalse((notes / "COMPLETE.md").exists())
            needs = notes / "NEEDS_OWNER.md"
            self.assertTrue(needs.is_file())
            self.assertIn("escalate-no-complete", needs.read_text(encoding="utf-8"))

    def test_dry_run_stop_goal_met_writes_complete(self) -> None:
        """VERDICT: STOP writes COMPLETE only with explicit goal-met language."""
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: STOP\n"
                "IMPROVE: none\n"
                "EFFECT: goal met — overall goal is complete\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "stop-goal-met",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--dry-run",
                    ]
                )
            self.assertEqual(code, 0)
            self.assertTrue((notes / "COMPLETE.md").is_file())

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: STOP\n"
                "IMPROVE: none\n"
                "EFFECT: pause for now; goal not finished\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "stop-without-goal-met",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--dry-run",
                    ]
                )
            self.assertEqual(code, 0)
            self.assertFalse((notes / "COMPLETE.md").exists())
            self.assertFalse((notes / "NEEDS_OWNER.md").exists())

    def test_escalate_stop_writes_needs_owner_without_apply(self) -> None:
        """Pure-function path: resolve ESCALATE + write NEEDS_OWNER like run_turns."""
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            review = (
                "# Turn 1 review\n\n"
                "VERDICT: ESCALATE\n"
                "IMPROVE: none\n"
                "EFFECT: blocked - needs human judgment on API shape\n"
            )
            verdict, vnotes = turns.resolve_review_verdict(review)
            self.assertEqual(verdict, "ESCALATE")
            self.assertEqual(vnotes, [])
            # Same as DONE/STOP: no APPLY; stop and leave owner note.
            self.assertNotEqual(verdict, "REVISE")
            turns.write_needs_owner(
                notes,
                goal="choose API",
                turn=1,
                why=turns.escalate_why_excerpt(review),
            )
            needs = (notes / "NEEDS_OWNER.md").read_text(encoding="utf-8")
            self.assertIn("choose API", needs)
            self.assertIn("human judgment", needs.lower())
            self.assertIn("1", needs)

            plan_escalate = "STATUS: ESCALATE\nTASK: none\nreason: pick storage backend\n"
            self.assertTrue(turns.parse_plan_escalate(plan_escalate))
            turns.write_needs_owner(
                notes,
                goal="choose API",
                turn=3,
                why=turns.escalate_why_excerpt(plan_escalate),
            )
            needs3 = (notes / "NEEDS_OWNER.md").read_text(encoding="utf-8")
            self.assertIn("## Turn\n\n3\n", needs3)
            self.assertIn("storage backend", needs3)
            self.assertIn("--resume", needs3)
            self.assertNotIn("(coming)", needs3)

    def test_resolve_resume_start_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)

            def write(name: str, body: str) -> None:
                (notes / name).write_text(body, encoding="utf-8")

            # Empty notes → start at 1
            self.assertEqual(turns.resolve_resume_start_turn(notes), 1)

            write(
                "TURN1_REVIEW.md",
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: yes\n",
            )
            self.assertEqual(turns.resolve_resume_start_turn(notes), 2)

            write(
                "TURN2_REVIEW.md",
                "VERDICT: ESCALATE\nIMPROVE: none\nEFFECT: needs owner\n",
            )
            self.assertEqual(turns.resolve_resume_start_turn(notes), 3)

            # Planner ESCALATE before fix: plan ready, review skeleton → retry n
            write(
                "TURN3_PLAN.md",
                "STATUS: ESCALATE\nTASK: none\nreason: pick A or B\n",
            )
            write("TURN3_RESULT.md", "# Turn 3 result\n\n_(pending)_\n")
            write("TURN3_REVIEW.md", "# Turn 3 review\n\n_(pending)_\n")
            self.assertEqual(turns.resolve_resume_start_turn(notes), 3)

            # Clear turn 3 incomplete; result-without-review mid-crash → resume 4
            for suffix in ("PLAN", "RESULT", "REVIEW"):
                (notes / f"TURN3_{suffix}.md").unlink(missing_ok=True)
            write(
                "TURN3_REVIEW.md",
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: ok\n",
            )
            write(
                "TURN4_PLAN.md",
                "STATUS: CONTINUE\nTASK: do Y\nDONE_WHEN: tests\n",
            )
            write(
                "TURN4_RESULT.md",
                "DONE: did Y\nVERIFIED: unit tests\nFILES: a.py\n",
            )
            # no TURN4_REVIEW
            self.assertEqual(turns.resolve_resume_start_turn(notes), 4)

    def test_resolve_resume_start_turn_past_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            (notes / f"TURN{turns.MAX_TURNS}_REVIEW.md").write_text(
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: done\n",
                encoding="utf-8",
            )
            with self.assertRaises(RuntimeError) as ctx:
                turns.resolve_resume_start_turn(notes)
            self.assertIn("MAX_TURNS", str(ctx.exception))

    def test_resume_arg_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing-notes"
            code = turns.main(
                [
                    "--resume",
                    "--notes-dir",
                    str(missing),
                    "--coder",
                    "c",
                    "--dry-run",
                ]
            )
            self.assertEqual(code, 2)

            empty = Path(tmp) / "empty-notes"
            empty.mkdir()
            code = turns.main(
                [
                    "--resume",
                    "--notes-dir",
                    str(empty),
                    "--coder",
                    "c",
                    "--dry-run",
                ]
            )
            self.assertEqual(code, 2)

            code = turns.main(
                [
                    "--resume",
                    "--coder",
                    "c",
                    "--dry-run",
                    "--goal",
                    "x",
                ]
            )
            self.assertEqual(code, 2)

    def test_resume_loads_goal_from_run_json_and_needs_owner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            notes.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: ok\n",
                encoding="utf-8",
            )
            turns.write_run_meta(
                notes,
                goal="from-run-json",
                workdir=Path(tmp),
                max_turns=5,
            )
            args = turns.build_parser().parse_args(
                [
                    "--resume",
                    "--notes-dir",
                    str(notes),
                    "--turns",
                    "1",
                    "--coder",
                    "c",
                    "--dry-run",
                ]
            )
            workdir, notes_dir, _c, start, end = turns.prepare_run_context(args)
            self.assertEqual(args.goal, "from-run-json")
            self.assertEqual(notes_dir, notes.resolve())
            self.assertEqual(start, 2)
            self.assertEqual(end, 2)
            self.assertEqual(workdir, Path(tmp).resolve())

            # Without run.json, fall back to NEEDS_OWNER.md ## Goal
            (notes / turns.RUN_META_NAME).unlink()
            turns.write_needs_owner(
                notes,
                goal="from-needs-owner",
                turn=1,
                why="pick approach",
            )
            args = turns.build_parser().parse_args(
                [
                    "--resume",
                    "--notes-dir",
                    str(notes),
                    "--turns",
                    "1",
                    "--coder",
                    "c",
                    "--dry-run",
                ]
            )
            turns.prepare_run_context(args)
            self.assertEqual(args.goal, "from-needs-owner")

    def test_dry_run_resume_starts_at_next_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: ESCALATE\nIMPROVE: none\nEFFECT: owner needed\n",
                encoding="utf-8",
            )
            (notes / "TURN1_PLAN.md").write_text(
                "STATUS: CONTINUE\nTASK: first\nDONE_WHEN: ok\n",
                encoding="utf-8",
            )
            (notes / "TURN1_RESULT.md").write_text(
                "DONE: first\nVERIFIED: check\nFILES: none\n",
                encoding="utf-8",
            )
            turns.write_run_meta(
                notes,
                goal="resume-demo-goal",
                workdir=work,
                max_turns=5,
            )
            turns.write_needs_owner(
                notes,
                goal="resume-demo-goal",
                turn=1,
                why="owner needed",
            )
            import io
            from contextlib import redirect_stdout

            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--resume",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--turns",
                        "1",
                        "--dry-run",
                    ]
                )
            out = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertIn("======== TURN 2/2: instruct ========", out)
            self.assertIn("resume: starting at turn 2", out)
            self.assertIn("resume-demo-goal", out)
            self.assertTrue((notes / "TURN2_PLAN.md").exists())
            self.assertTrue((notes / "SUMMARY.md").exists())
            # Prior turn artifacts kept; NEEDS_OWNER archived on resume start
            self.assertTrue((notes / "TURN1_REVIEW.md").exists())
            self.assertFalse((notes / "NEEDS_OWNER.md").exists())
            self.assertTrue((notes / "NEEDS_OWNER.prev.md").exists())

    def test_owner_reply_cli_wins_over_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            (notes / turns.OWNER_REPLY_NAME).write_text(
                "from-file\n", encoding="utf-8"
            )
            resolved = turns.load_owner_reply_for_resume(
                notes, cli_owner_reply="from-cli"
            )
            self.assertEqual(resolved, "from-cli")
            file_only = turns.load_owner_reply_for_resume(
                notes, cli_owner_reply=None
            )
            self.assertEqual(file_only, "from-file")
            whitespace_cli = turns.load_owner_reply_for_resume(
                notes, cli_owner_reply="   \n"
            )
            self.assertEqual(whitespace_cli, "from-file")
            empty_notes = Path(tmp) / "empty"
            empty_notes.mkdir()
            self.assertIsNone(
                turns.load_owner_reply_for_resume(empty_notes, cli_owner_reply=None)
            )

    def test_owner_reply_inject_once_on_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: ESCALATE\nIMPROVE: none\nEFFECT: owner needed\n",
                encoding="utf-8",
            )
            (notes / "TURN1_PLAN.md").write_text(
                "STATUS: CONTINUE\nTASK: first\nDONE_WHEN: ok\n",
                encoding="utf-8",
            )
            (notes / "TURN1_RESULT.md").write_text(
                "DONE: first\nVERIFIED: check\nFILES: none\n",
                encoding="utf-8",
            )
            turns.write_run_meta(
                notes,
                goal="owner-reply-goal",
                workdir=work,
                max_turns=5,
            )
            (notes / turns.OWNER_REPLY_NAME).write_text(
                "Prefer approach B; skip A.\n", encoding="utf-8"
            )
            import io
            from contextlib import redirect_stdout

            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--resume",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--turns",
                        "1",
                        "--dry-run",
                    ]
                )
            out = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertIn(turns.OWNER_REPLY_HEADER, out)
            self.assertIn("Prefer approach B; skip A.", out)
            self.assertIn("======== TURN 2/2: instruct ========", out)
            self.assertIn("======== TURN 2/2: fix ========", out)
            # Consumed: hash in run.json and/or file renamed
            meta = turns.load_run_meta(notes)
            self.assertEqual(
                meta.get(turns.OWNER_REPLY_META_KEY),
                turns.owner_reply_digest("Prefer approach B; skip A."),
            )
            self.assertFalse((notes / turns.OWNER_REPLY_NAME).exists())
            self.assertTrue((notes / turns.OWNER_REPLY_CONSUMED_NAME).exists())

            # Second resume with same reply material: no re-injection
            (notes / turns.OWNER_REPLY_NAME).write_text(
                "Prefer approach B; skip A.\n", encoding="utf-8"
            )
            # Dry-run wrote TURN2 review APPROVE; remove so resume stays at 2
            for suffix in ("PLAN", "RESULT", "REVIEW"):
                (notes / f"TURN2_{suffix}.md").unlink(missing_ok=True)
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                code2 = turns.main(
                    [
                        "--from-here",
                        "--resume",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--turns",
                        "1",
                        "--dry-run",
                    ]
                )
            out2 = buf2.getvalue()
            self.assertEqual(code2, 0)
            self.assertNotIn(turns.OWNER_REPLY_HEADER, out2)
            self.assertNotIn("Prefer approach B; skip A.", out2)

    def test_owner_reply_cli_over_file_on_resume_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: ok\n",
                encoding="utf-8",
            )
            turns.write_run_meta(
                notes, goal="cli-wins", workdir=work, max_turns=5
            )
            (notes / turns.OWNER_REPLY_NAME).write_text(
                "file-text\n", encoding="utf-8"
            )
            import io
            from contextlib import redirect_stdout

            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--resume",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--turns",
                        "1",
                        "--owner-reply",
                        "cli-text-wins",
                        "--dry-run",
                    ]
                )
            out = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertIn("cli-text-wins", out)
            self.assertNotIn("file-text", out)
            meta = turns.load_run_meta(notes)
            self.assertEqual(
                meta.get(turns.OWNER_REPLY_META_KEY),
                turns.owner_reply_digest("cli-text-wins"),
            )

    def test_owner_reply_rejected_without_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code = turns.main(
                [
                    "--coder",
                    "c",
                    "--reviewer",
                    "r",
                    "--goal",
                    "x",
                    "--notes-dir",
                    str(Path(tmp) / "notes"),
                    "--owner-reply",
                    "should fail",
                    "--dry-run",
                ]
            )
            self.assertEqual(code, 2)

    def test_owner_reply_helpers_digest_and_skip(self) -> None:
        text = "use option C"
        digest = turns.owner_reply_digest(text)
        self.assertEqual(digest, turns.owner_reply_digest("  use option C\n"))
        self.assertTrue(turns.should_inject_owner_reply({}, text))
        self.assertFalse(
            turns.should_inject_owner_reply({turns.OWNER_REPLY_META_KEY: digest}, text)
        )
        self.assertFalse(turns.should_inject_owner_reply({}, None))
        self.assertFalse(turns.should_inject_owner_reply({}, "  \n"))
        prefix = turns.format_owner_reply_prefix(text)
        self.assertTrue(prefix.startswith(turns.OWNER_REPLY_HEADER))
        self.assertIn(text, prefix)
        self.assertTrue(prefix.endswith("\n\n"))

    def test_rejects_turns_above_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code = turns.main(
                [
                    "--coder",
                    "coder",
                    "--reviewer",
                    "reviewer",
                    "--turns",
                    "11",
                    "--goal",
                    "x",
                    "--notes-dir",
                    str(Path(tmp) / "notes"),
                    "--dry-run",
                ]
            )
            self.assertEqual(code, 2)

    def test_resolve_agent_in_pane(self) -> None:
        payload = {
            "result": {
                "agents": [
                    {"name": "coder", "pane_id": "w1:p1"},
                    {"pane_id": "w1:p2", "terminal_id": "t2"},
                ]
            }
        }
        with mock.patch.object(turns, "herdr_json", return_value=payload):
            self.assertEqual(turns.resolve_agent_in_pane("herdr", "w1:p1"), "coder")
            # name missing → pane_id before terminal_id (same as summarize_herdr_tabs)
            self.assertEqual(turns.resolve_agent_in_pane("herdr", "w1:p2"), "w1:p2")
            with self.assertRaises(RuntimeError):
                turns.resolve_agent_in_pane("herdr", "w1:p9")

    def test_resolve_roles_from_here_self_mode(self) -> None:
        args = turns.build_parser().parse_args(
            [
                "--from-here",
                "--self",
                "--goal",
                "g",
                "--dry-run",
            ]
        )
        with mock.patch.object(turns, "resolve_from_here", return_value="me"):
            planner, coder, reviewer = turns.resolve_roles(args)
        self.assertEqual((planner, coder, reviewer), ("me", "me", "me"))

    def test_wants_nested_pair_default_from_here(self) -> None:
        nested = turns.build_parser().parse_args(
            ["--from-here", "--goal", "g", "--dry-run"]
        )
        self.assertTrue(turns.wants_nested_pair(nested))
        self_mode = turns.build_parser().parse_args(
            ["--from-here", "--self", "--goal", "g", "--dry-run"]
        )
        self.assertFalse(turns.wants_nested_pair(self_mode))

    def test_default_constraints_path_exists(self) -> None:
        path = turns.default_constraints_path()
        self.assertTrue(path.is_file(), msg=str(path))
        self.assertEqual(path.name, turns.DEFAULT_CONSTRAINTS_FILENAME)
        text = path.read_text(encoding="utf-8")
        self.assertIn("Write boundaries", text)
        self.assertIn("Do **not** `git commit`", text)
        self.assertIn("src/", text)

    def test_resolve_effective_constraints_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            custom = Path(tmp) / "custom.md"
            custom.write_text("# custom\n", encoding="utf-8")

            # Always-on default when neither flag set
            args = turns.build_parser().parse_args(
                ["--from-here", "--goal", "g", "--dry-run"]
            )
            path, use_default = turns.resolve_effective_constraints(args)
            self.assertTrue(use_default)
            self.assertEqual(path, turns.default_constraints_path())

            # --no-default-constraints opts out
            args_off = turns.build_parser().parse_args(
                [
                    "--from-here",
                    "--goal",
                    "g",
                    "--no-default-constraints",
                    "--dry-run",
                ]
            )
            path_off, use_off = turns.resolve_effective_constraints(args_off)
            self.assertIsNone(path_off)
            self.assertFalse(use_off)

            # Explicit --constraints replaces default
            args_custom = turns.build_parser().parse_args(
                [
                    "--from-here",
                    "--goal",
                    "g",
                    "--constraints",
                    str(custom),
                    "--dry-run",
                ]
            )
            path_c, use_c = turns.resolve_effective_constraints(args_custom)
            self.assertEqual(path_c, custom.resolve())
            self.assertFalse(use_c)

            # --constraints wins over --no-default-constraints
            args_both = turns.build_parser().parse_args(
                [
                    "--from-here",
                    "--goal",
                    "g",
                    "--constraints",
                    str(custom),
                    "--no-default-constraints",
                    "--dry-run",
                ]
            )
            path_b, use_b = turns.resolve_effective_constraints(args_both)
            self.assertEqual(path_b, custom.resolve())
            self.assertFalse(use_b)

    def test_dry_run_prompts_mention_default_constraints(self) -> None:
        import io
        from contextlib import redirect_stdout

        default_path = str(turns.default_constraints_path())
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "constraints-default",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--dry-run",
                    ]
                )
            out = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertIn(default_path, out)
            self.assertIn("Read and follow", out)
            meta = turns.load_run_meta(notes)
            self.assertTrue(meta.get("use_default_constraints"))
            self.assertEqual(meta.get("constraints"), default_path)

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "constraints-none",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--no-default-constraints",
                        "--dry-run",
                    ]
                )
            out = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertNotIn(default_path, out)
            self.assertIn("Keep each turn small and verifiable", out)
            meta = turns.load_run_meta(notes)
            self.assertFalse(meta.get("use_default_constraints"))
            self.assertNotIn("constraints", meta)

        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            work = Path(tmp) / "work"
            notes.mkdir()
            work.mkdir()
            custom = Path(tmp) / "my-constraints.md"
            custom.write_text("# mine\n", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = turns.main(
                    [
                        "--from-here",
                        "--turns",
                        "1",
                        "--goal",
                        "constraints-custom",
                        "--notes-dir",
                        str(notes),
                        "--workdir",
                        str(work),
                        "--constraints",
                        str(custom),
                        "--dry-run",
                    ]
                )
            out = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertIn(str(custom.resolve()), out)
            self.assertNotIn(default_path, out)
            meta = turns.load_run_meta(notes)
            self.assertFalse(meta.get("use_default_constraints"))
            self.assertEqual(meta.get("constraints"), str(custom.resolve()))

    def test_constraints_persist_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            notes.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: ok\n",
                encoding="utf-8",
            )
            default_path = turns.default_constraints_path()
            turns.write_run_meta(
                notes,
                goal="c-resume",
                workdir=Path(tmp),
                max_turns=5,
                constraints=default_path,
                use_default_constraints=True,
            )
            args = turns.build_parser().parse_args(
                [
                    "--resume",
                    "--notes-dir",
                    str(notes),
                    "--turns",
                    "1",
                    "--coder",
                    "c",
                    "--dry-run",
                ]
            )
            _workdir, _notes, constraints, _s, _e = turns.prepare_run_context(
                args
            )
            self.assertTrue(args.use_default_constraints)
            self.assertEqual(constraints, default_path)

            # Opt-out persisted
            turns.write_run_meta(
                notes,
                goal="c-resume",
                workdir=Path(tmp),
                max_turns=5,
                constraints=None,
                use_default_constraints=False,
            )
            args2 = turns.build_parser().parse_args(
                [
                    "--resume",
                    "--notes-dir",
                    str(notes),
                    "--turns",
                    "1",
                    "--coder",
                    "c",
                    "--dry-run",
                ]
            )
            _w2, _n2, c2, _s2, _e2 = turns.prepare_run_context(args2)
            self.assertFalse(args2.use_default_constraints)
            self.assertIsNone(c2)

            # Custom path persisted
            custom = Path(tmp) / "cust.md"
            custom.write_text("x\n", encoding="utf-8")
            turns.write_run_meta(
                notes,
                goal="c-resume",
                workdir=Path(tmp),
                max_turns=5,
                constraints=custom,
                use_default_constraints=False,
            )
            args3 = turns.build_parser().parse_args(
                [
                    "--resume",
                    "--notes-dir",
                    str(notes),
                    "--turns",
                    "1",
                    "--coder",
                    "c",
                    "--dry-run",
                ]
            )
            _w3, _n3, c3, _s3, _e3 = turns.prepare_run_context(args3)
            self.assertFalse(args3.use_default_constraints)
            self.assertEqual(c3, custom.resolve())

    def test_default_agent_args_include_yolo(self) -> None:
        self.assertEqual(turns.DEFAULT_AGENT_KIND, "cursor")
        self.assertEqual(turns.DEFAULT_AGENT_ARGS, ["--yolo"])
        args = turns.build_parser().parse_args(
            ["--from-here", "--goal", "g", "--dry-run"]
        )
        self.assertIsNone(args.agent_args)
        self.assertIsNone(args.planner_args)
        self.assertIsNone(args.coder_args)
        self.assertIsNone(args.reviewer_args)

    def test_resolve_role_agent_args_fallback_and_replace(self) -> None:
        # Default → all roles get DEFAULT_AGENT_ARGS
        args = turns.build_parser().parse_args(
            ["--from-here", "--goal", "g", "--dry-run"]
        )
        self.assertEqual(
            turns.resolve_role_agent_args(args),
            (["--yolo"], ["--yolo"], ["--yolo"]),
        )

        # Shared --agent-arg only (use = form so values may start with -)
        args_shared = turns.build_parser().parse_args(
            [
                "--from-here",
                "--goal",
                "g",
                "--agent-arg=--trust",
                "--dry-run",
            ]
        )
        self.assertEqual(
            turns.resolve_role_agent_args(args_shared),
            (["--trust"], ["--trust"], ["--trust"]),
        )

        # --coder-arg replaces shared for coder only (no merge)
        args_mix = turns.build_parser().parse_args(
            [
                "--from-here",
                "--goal",
                "g",
                "--agent-arg=--yolo",
                "--coder-arg=--trust",
                "--reviewer-arg=--model",
                "--reviewer-arg",
                "composer-2.5",
                "--dry-run",
            ]
        )
        planner, coder, reviewer = turns.resolve_role_agent_args(args_mix)
        self.assertEqual(planner, ["--yolo"])
        self.assertEqual(coder, ["--trust"])
        self.assertEqual(reviewer, ["--model", "composer-2.5"])

        # planner-arg only; others fall back to default
        args_planner = turns.build_parser().parse_args(
            [
                "--from-here",
                "--goal",
                "g",
                "--planner-arg=--verbose",
                "--dry-run",
            ]
        )
        self.assertEqual(
            turns.resolve_role_agent_args(args_planner),
            (["--verbose"], ["--yolo"], ["--yolo"]),
        )

    def test_resolve_roles_from_here_self_with_separate_reviewer(self) -> None:
        args = turns.build_parser().parse_args(
            [
                "--from-here",
                "--self",
                "--reviewer",
                "reviewer",
                "--goal",
                "g",
                "--dry-run",
            ]
        )
        with mock.patch.object(turns, "resolve_from_here", return_value="me"):
            planner, coder, reviewer = turns.resolve_roles(args)
        self.assertEqual((planner, coder, reviewer), ("me", "me", "reviewer"))

    def test_session_cli_env_unsets_parent_ids(self) -> None:
        env = turns.session_cli_env("turns-demo")
        self.assertEqual(env["HERDR_SESSION"], "turns-demo")
        self.assertIsNone(env["HERDR_SOCKET_PATH"])
        self.assertIsNone(env["HERDR_PANE_ID"])

    def test_herdr_run_allows_empty_quiet_success(self) -> None:
        fake = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(turns.subprocess, "run", return_value=fake):
            self.assertIsNone(
                turns.herdr_run("herdr", ["pane", "run", "w1:p1", "true"], allow_empty=True)
            )
            with self.assertRaises(RuntimeError):
                turns.herdr_run("herdr", ["pane", "list"], allow_empty=False)

    def test_nested_launch_command_avoids_parent_session_flag(self) -> None:
        cmd = turns.nested_herdr_launch_command(
            "/bin/herdr",
            session="turns-demo",
            config_path=Path("/tmp/cfg.toml"),
        )
        self.assertIn("HERDR_SESSION=turns-demo", cmd)
        self.assertIn("HERDR_CONFIG_PATH=/tmp/cfg.toml", cmd)
        self.assertIn("/bin/herdr", cmd)
        # Parent `herdr pane run ... --session` would target a missing socket.
        self.assertNotIn("--session", cmd)
        # Must be one pane-run COMMAND (not bash -lc word-split).
        self.assertFalse(cmd.startswith("bash "))

    def test_nested_config_disables_onboarding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = turns.write_nested_config(Path(tmp))
            text = path.read_text(encoding="utf-8")
        self.assertIn("onboarding = false", text)
        self.assertIn("allow_nested = true", text)

    def test_launcher_summary_prompt_includes_report_paths(self) -> None:
        text = turns.launcher_summary_prompt(
            summary="# 自己改善レポート\n\nok\n",
            report_path=Path("/work/自己改善20261015120000.md"),
            notes_dir=Path("/work/herdr-turns-notes"),
        )
        self.assertIn("全ターンサマリー", text)
        self.assertIn("自己改善20261015120000.md", text)
        self.assertIn("SUMMARY.md", text)
        self.assertIn("# 自己改善レポート", text)

    def test_assign_nested_2x2_panes_layout(self) -> None:
        roles = turns.assign_nested_2x2_panes("p1", "p2", "p3", "p4")
        self.assertEqual(
            roles,
            {
                "director": "p1",
                "coder": "p2",
                "reviewer": "p3",
                "spare": "p4",
            },
        )

    def test_spawn_nested_builds_2x2_and_starts_director_team(self) -> None:
        calls: list[tuple[list[str], dict | None]] = []
        split_ids = iter(["outer", "coder-pane", "reviewer-pane", "spare-pane"])

        def fake_herdr_json(herdr: str, argv: list[str], env=None) -> dict:
            del herdr
            calls.append((list(argv), env))
            if argv[:2] == ["pane", "split"]:
                pane_id = next(split_ids)
                return {"result": {"pane": {"pane_id": pane_id}}}
            if argv[:2] == ["agent", "start"]:
                return {"ok": True}
            raise AssertionError(f"unexpected herdr_json {argv}")

        def fake_herdr_run(herdr: str, argv: list[str], *, env=None, allow_empty=False):
            del herdr, allow_empty
            calls.append((list(argv), env))
            return None

        with tempfile.TemporaryDirectory() as tmp, isolate_nested_work_root(tmp):
            notes = Path(tmp)
            (notes / "launcher-pane").write_text("parent:p0\n", encoding="utf-8")
            (notes / "launcher-herdr-env").write_text("1\n", encoding="utf-8")
            with (
                mock.patch.object(turns, "herdr_json", side_effect=fake_herdr_json),
                mock.patch.object(turns, "herdr_run", side_effect=fake_herdr_run),
                mock.patch.object(
                    turns,
                    "wait_for_session_panes",
                    return_value=[{"pane_id": "root-pane"}],
                ),
                mock.patch.dict(os.environ, {"HERDR_ENV": "1"}, clear=False),
            ):
                nested = turns.spawn_nested_coder_reviewer(
                    "herdr",
                    workdir=Path(tmp),
                    kind="cursor",
                    planner_args=["--yolo"],
                    coder_args=["--yolo"],
                    reviewer_args=["--yolo"],
                    parent_pane_id="parent:p0",
                    notes_dir=notes,
                )

        self.assertEqual(nested.director, "director")
        self.assertEqual(nested.planner, "director")
        self.assertEqual(nested.coder, "coder")
        self.assertEqual(nested.reviewer, "reviewer")
        self.assertEqual(nested.spare_pane_id, "spare-pane")
        self.assertEqual(nested.outer_pane_id, "outer")

        agent_starts = [
            argv for argv, _env in calls if argv[:2] == ["agent", "start"]
        ]
        self.assertEqual(
            [argv[2] for argv in agent_starts],
            ["director", "coder", "reviewer"],
        )
        self.assertEqual(
            [argv[argv.index("--pane") + 1] for argv in agent_starts],
            ["root-pane", "coder-pane", "reviewer-pane"],
        )
        for argv in agent_starts:
            dash = argv.index("--")
            self.assertEqual(argv[dash + 1 :], ["--yolo"])
        renames = [
            argv for argv, _env in calls if argv[:2] == ["pane", "rename"]
        ]
        self.assertEqual(
            [(argv[2], argv[3]) for argv in renames],
            [
                ("root-pane", "director"),
                ("coder-pane", "coder"),
                ("reviewer-pane", "reviewer"),
                ("spare-pane", "spare"),
            ],
        )
        nested_splits = [
            argv
            for argv, env in calls
            if argv[:2] == ["pane", "split"] and env is not None
        ]
        self.assertEqual(
            [argv[argv.index("--direction") + 1] for argv in nested_splits],
            ["right", "down", "down"],
        )

    def test_spawn_nested_uses_distinct_per_role_args(self) -> None:
        calls: list[tuple[list[str], dict | None]] = []
        split_ids = iter(["outer", "coder-pane", "reviewer-pane", "spare-pane"])

        def fake_herdr_json(herdr: str, argv: list[str], env=None) -> dict:
            del herdr
            calls.append((list(argv), env))
            if argv[:2] == ["pane", "split"]:
                return {"result": {"pane": {"pane_id": next(split_ids)}}}
            if argv[:2] == ["agent", "start"]:
                return {"ok": True}
            if argv[:2] == ["pane", "rename"]:
                return {"ok": True}
            raise AssertionError(f"unexpected herdr_json {argv}")

        def fake_herdr_run(herdr: str, argv: list[str], *, env=None, allow_empty=False):
            del herdr, allow_empty
            calls.append((list(argv), env))
            return None

        with tempfile.TemporaryDirectory() as tmp, isolate_nested_work_root(tmp):
            notes = Path(tmp)
            (notes / "launcher-pane").write_text("parent:p0\n", encoding="utf-8")
            (notes / "launcher-herdr-env").write_text("1\n", encoding="utf-8")
            with (
                mock.patch.object(turns, "herdr_json", side_effect=fake_herdr_json),
                mock.patch.object(turns, "herdr_run", side_effect=fake_herdr_run),
                mock.patch.object(
                    turns,
                    "wait_for_session_panes",
                    return_value=[{"pane_id": "root-pane"}],
                ),
                mock.patch.dict(os.environ, {"HERDR_ENV": "1"}, clear=False),
            ):
                turns.spawn_nested_coder_reviewer(
                    "herdr",
                    workdir=Path(tmp),
                    kind="cursor",
                    planner_args=["--yolo"],
                    coder_args=["--trust"],
                    reviewer_args=["--model", "composer-2.5"],
                    parent_pane_id="parent:p0",
                    notes_dir=notes,
                )

        by_name = {
            argv[2]: argv
            for argv, _env in calls
            if argv[:2] == ["agent", "start"]
        }
        self.assertEqual(
            by_name["director"][by_name["director"].index("--") + 1 :],
            ["--yolo"],
        )
        self.assertEqual(
            by_name["coder"][by_name["coder"].index("--") + 1 :],
            ["--trust"],
        )
        self.assertEqual(
            by_name["reviewer"][by_name["reviewer"].index("--") + 1 :],
            ["--model", "composer-2.5"],
        )

        # Empty role list → no trailing "--"
        calls.clear()
        split_ids = iter(["outer", "coder-pane", "reviewer-pane", "spare-pane"])
        with tempfile.TemporaryDirectory() as tmp, isolate_nested_work_root(tmp):
            notes = Path(tmp)
            (notes / "launcher-pane").write_text("parent:p0\n", encoding="utf-8")
            (notes / "launcher-herdr-env").write_text("1\n", encoding="utf-8")
            with (
                mock.patch.object(turns, "herdr_json", side_effect=fake_herdr_json),
                mock.patch.object(turns, "herdr_run", side_effect=fake_herdr_run),
                mock.patch.object(
                    turns,
                    "wait_for_session_panes",
                    return_value=[{"pane_id": "root-pane"}],
                ),
                mock.patch.dict(os.environ, {"HERDR_ENV": "1"}, clear=False),
            ):
                turns.spawn_nested_coder_reviewer(
                    "herdr",
                    workdir=Path(tmp),
                    kind="cursor",
                    planner_args=[],
                    coder_args=[],
                    reviewer_args=[],
                    parent_pane_id="parent:p0",
                    notes_dir=notes,
                )
        for argv, _env in calls:
            if argv[:2] == ["agent", "start"]:
                self.assertNotIn("--", argv)

    def test_role_agent_args_persist_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "notes"
            notes.mkdir()
            (notes / "TURN1_REVIEW.md").write_text(
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: ok\n",
                encoding="utf-8",
            )
            turns.write_run_meta(
                notes,
                goal="role-args",
                workdir=Path(tmp),
                max_turns=5,
                planner_args=["--yolo"],
                coder_args=["--trust"],
                reviewer_args=["--model", "composer-2.5"],
            )
            meta = turns.load_run_meta(notes)
            self.assertEqual(meta.get("planner_args"), ["--yolo"])
            self.assertEqual(meta.get("coder_args"), ["--trust"])
            self.assertEqual(
                meta.get("reviewer_args"), ["--model", "composer-2.5"]
            )

            args = turns.build_parser().parse_args(
                [
                    "--resume",
                    "--notes-dir",
                    str(notes),
                    "--turns",
                    "1",
                    "--coder",
                    "c",
                    "--dry-run",
                ]
            )
            turns.prepare_run_context(args)
            self.assertEqual(args.planner_args, ["--yolo"])
            self.assertEqual(args.coder_args, ["--trust"])
            self.assertEqual(args.reviewer_args, ["--model", "composer-2.5"])
            self.assertEqual(
                turns.resolve_role_agent_args(args),
                (["--yolo"], ["--trust"], ["--model", "composer-2.5"]),
            )

            # CLI --coder-arg overrides meta coder only
            args2 = turns.build_parser().parse_args(
                [
                    "--resume",
                    "--notes-dir",
                    str(notes),
                    "--turns",
                    "1",
                    "--coder",
                    "c",
                    "--coder-arg=--fresh",
                    "--dry-run",
                ]
            )
            turns.prepare_run_context(args2)
            self.assertEqual(args2.coder_args, ["--fresh"])
            self.assertEqual(args2.planner_args, ["--yolo"])
            self.assertEqual(
                turns.resolve_role_agent_args(args2),
                (["--yolo"], ["--fresh"], ["--model", "composer-2.5"]),
            )

    def test_cleanup_nested_pair_stops_session_and_closes_pane(self) -> None:
        nested = turns.NestedPair(
            session="turns-demo",
            outer_pane_id="w2:p9",
            director="director",
            coder="coder",
            reviewer="reviewer",
            planner="director",
            spare_pane_id="w1:p4",
            config_path=Path("/tmp/cfg.toml"),
            work_root=Path("/tmp/work"),
        )
        calls: list[list[str]] = []

        def fake_herdr_json(_herdr: str, argv: list[str], env=None) -> dict:
            del env
            calls.append(list(argv))
            return {"ok": True}

        with mock.patch.object(turns, "herdr_json", side_effect=fake_herdr_json):
            turns.cleanup_nested_pair("herdr", nested)
        self.assertEqual(
            calls,
            [
                ["session", "stop", "turns-demo"],
                ["session", "delete", "turns-demo"],
                ["pane", "close", "w2:p9"],
            ],
        )

    def test_deliver_summary_to_caller_prompts_launcher_agent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            (notes / "launcher-pane").write_text("w2:p1\n", encoding="utf-8")
            prompted: list[tuple[str, str]] = []

            def fake_resolve(_herdr: str, pane_id: str) -> str:
                self.assertEqual(pane_id, "w2:p1")
                return "launcher-agent"

            def fake_prompt_and_wait(
                herdr: str,
                target: str,
                text: str,
                *,
                timeout_ms: int,
                poll_seconds: float = 1.0,
                env=None,
            ) -> None:
                del herdr, poll_seconds, env
                prompted.append((target, text))
                self.assertEqual(timeout_ms, 600_000)

            with (
                mock.patch.dict(os.environ, {"HERDR_PANE_ID": ""}, clear=False),
                mock.patch.object(
                    turns, "resolve_agent_in_pane", side_effect=fake_resolve
                ),
                mock.patch.object(
                    turns, "prompt_and_wait", side_effect=fake_prompt_and_wait
                ),
            ):
                turns.deliver_summary_to_caller(
                    "herdr",
                    "# summary body\n",
                    report_path=Path("/work/自己改善.md"),
                    notes_dir=notes,
                    timeout_ms=600_000,
                )
            self.assertEqual(len(prompted), 1)
            self.assertEqual(prompted[0][0], "launcher-agent")
            self.assertIn("# summary body", prompted[0][1])

    def test_persist_and_load_launcher_pane(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            with mock.patch.dict(os.environ, {"HERDR_PANE_ID": "w9:p9", "HERDR_ENV": "1"}):
                turns.persist_launcher_context(notes)
            self.assertEqual(
                (notes / "launcher-pane").read_text(encoding="utf-8").strip(),
                "w9:p9",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(turns.load_launcher_pane(notes), "w9:p9")

    def test_from_here_requires_herdr_pane_id(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "HERDR_PANE_ID"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError) as ctx:
                turns.resolve_from_here("herdr")
        self.assertIn("HERDR_PANE_ID", str(ctx.exception))

    def test_render_summary_includes_plan_and_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            plan = notes / "TURN1_PLAN.md"
            result = notes / "TURN1_RESULT.md"
            review = notes / "TURN1_REVIEW.md"
            plan.write_text(
                "STATUS: CONTINUE\nTASK: do X\nDONE_WHEN: tests pass\n",
                encoding="utf-8",
            )
            result.write_text(
                "DONE: did X\nVERIFIED: unit tests\n",
                encoding="utf-8",
            )
            review.write_text(
                "VERDICT: APPROVE\nIMPROVE: none\nEFFECT: yes - X landed\n",
                encoding="utf-8",
            )
            rec = turns.TurnRecord(
                number=1,
                instruct_prompt="i",
                fix_prompt="f",
                review_prompt="r",
                apply_prompt=None,
                plan_path=plan,
                result_path=result,
                review_path=review,
                verdict="APPROVE",
                notes=["ok"],
            )
            summary = turns.render_summary(
                [rec],
                goal="大元ゴール",
                notes_dir=notes,
                max_turns=10,
                stop_reason=None,
            )
            self.assertIn("# 自己改善レポート（効果判定）", summary)
            self.assertIn("## 大元の指示", summary)
            self.assertIn("大元ゴール", summary)
            self.assertIn("**判定: 部分改善（継続余地あり）**", summary)
            self.assertIn("do X", summary)
            self.assertIn("did X", summary)
            self.assertIn("none", summary)
            self.assertIn("APPROVE", summary)

    def test_dry_run_from_here_nested_pair(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "herdr-turns-notes"
            code = turns.main(
                [
                    "--from-here",
                    "--turns",
                    "1",
                    "--goal",
                    "demo goal",
                    "--notes-dir",
                    str(notes),
                    "--workdir",
                    tmp,
                    "--dry-run",
                ]
            )
            self.assertEqual(code, 0)
            self.assertTrue((notes / "SUMMARY.md").exists())
            self.assertTrue((notes / "TURN1_PLAN.md").exists())
            reports = list(Path(tmp).glob("自己改善*.md"))
            self.assertEqual(len(reports), 1)
            self.assertRegex(reports[0].name, r"^自己改善\d{14}\.md$")
            report_text = reports[0].read_text(encoding="utf-8")
            self.assertIn("demo goal", report_text)
            self.assertIn("自己改善レポート（効果判定）", report_text)
            self.assertIn("大元の指示", report_text)

    def test_self_improve_report_filename(self) -> None:
        name = turns.self_improve_report_filename(
            datetime(2026, 10, 15, 10, 1, 23)
        )
        self.assertEqual(name, "自己改善20261015100123.md")

    def test_write_and_display_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp) / "work"
            notes = Path(tmp) / "notes"
            workdir.mkdir()
            notes.mkdir()
            when = datetime(2026, 10, 15, 12, 34, 56)
            path = turns.write_and_display_summary(
                "# 自己改善レポート（効果判定）\n\n## 大元の指示\n\ng\n",
                workdir=workdir,
                notes_dir=notes,
                when=when,
            )
            self.assertEqual(path.name, "自己改善20261015123456.md")
            self.assertTrue(path.exists())
            self.assertTrue((notes / "SUMMARY.md").exists())
            self.assertTrue((notes / "自己改善20261015123456.md").exists())

    def test_default_notes_dir_from_here(self) -> None:
        args = turns.build_parser().parse_args(
            ["--from-here", "--goal", "g", "--dry-run"]
        )
        with mock.patch.object(Path, "cwd", return_value=Path("/work")):
            path = turns.default_notes_dir(args)
        self.assertEqual(path, Path("/work/herdr-turns-notes").resolve())

    def test_daemonize_prints_pid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            fake = mock.Mock()
            fake.pid = 4242
            with mock.patch.object(turns.subprocess, "Popen", return_value=fake) as popen:
                code = turns.daemonize(
                    ["--from-here", "--turns", "2", "--goal", "g", "--daemon"],
                    notes_dir=notes,
                )
            self.assertEqual(code, 0)
            self.assertTrue(popen.called)
            cmd = popen.call_args[0][0]
            self.assertNotIn("--daemon", cmd)
            self.assertIn("--notes-dir", cmd)


class LeaderHubRoutingTests(unittest.TestCase):
    def _ns(self, **kwargs):
        ns = argparse.Namespace(
            leader=None,
            participants=None,
            order=None,
        )
        for key, value in kwargs.items():
            setattr(ns, key, value)
        return ns

    def test_resolve_leader_hub_allows_flexible_reports_without_a_cap(self) -> None:
        route = turns.resolve_leader_hub_route(
            self._ns(leader="lead", participants=["alpha", "beta", "gamma"])
        )
        self.assertEqual(route.leader, "lead")
        self.assertEqual(route.workers, ["alpha", "beta", "gamma"])
        self.assertEqual(route.order, ["alpha", "beta", "gamma"])
        seven = [f"w{i}" for i in range(7)]
        route7 = turns.resolve_leader_hub_route(
            self._ns(leader="lead", participants=seven)
        )
        self.assertEqual(route7.workers, seven)
        eight = [f"w{i}" for i in range(8)]
        route8 = turns.resolve_leader_hub_route(
            self._ns(leader="lead", participants=eight)
        )
        self.assertEqual(route8.workers, eight)
        # Legacy planner/coder/reviewer multiparty cap is unchanged.
        self.assertEqual(turns.MAX_PARTICIPANTS, 4)

    def test_resolve_leader_hub_rejects_empty_pool_and_leader_in_pool(self) -> None:
        with self.assertRaises(RuntimeError):
            turns.resolve_leader_hub_route(
                self._ns(leader="lead", participants=[])
            )
        with self.assertRaises(RuntimeError):
            turns.resolve_leader_hub_route(
                self._ns(leader="Lead", participants=["lead", "other"])
            )

    def test_resolve_leader_hub_order_override_among_reports(self) -> None:
        route = turns.resolve_leader_hub_route(
            self._ns(
                leader="boss",
                participants=["a", "b", "c"],
                order="c,a,b",
            )
        )
        self.assertEqual(route.order, ["c", "a", "b"])

    def test_parse_leader_directive_flexible_next_and_instruction(self) -> None:
        text = (
            "thinking...\n"
            "NEXT: beta\n"
            "INSTRUCTION: Act as verifier; check the diff and report gaps.\n"
            "More detail for beta.\n"
            "STATUS: CONTINUE\n"
        )
        d = turns.parse_leader_directive(
            text,
            known_agents=["boss", "alpha", "beta", "gamma"],
            default_next="alpha",
        )
        self.assertEqual(d.next_agent, "beta")
        self.assertEqual(d.status, "CONTINUE")
        self.assertIsNotNone(d.instruction)
        assert d.instruction is not None
        self.assertIn("Act as verifier", d.instruction)
        self.assertIn("More detail for beta", d.instruction)

    def test_parse_leader_directive_defaults_next_and_done(self) -> None:
        d = turns.parse_leader_directive(
            "STATUS: DONE\nNo more work.\n",
            known_agents=["boss", "a", "b"],
            default_next="a",
        )
        self.assertEqual(d.status, "DONE")
        self.assertEqual(d.next_agent, "a")
        self.assertIsNone(d.unknown_next)

    def test_parse_leader_directive_unknown_next_no_default_fallback(self) -> None:
        d = turns.parse_leader_directive(
            "NEXT: ghost\nROLE: x\nINSTRUCTION: nope\nSTATUS: CONTINUE\n",
            known_agents=["alpha", "beta"],
            default_next="alpha",
        )
        self.assertIsNone(d.next_agent)
        self.assertEqual(d.unknown_next, "ghost")
        self.assertNotEqual(d.next_agent, "alpha")

        # Omitted NEXT still uses default
        omitted = turns.parse_leader_directive(
            "INSTRUCTION: go\nSTATUS: CONTINUE\n",
            known_agents=["alpha", "beta"],
            default_next="beta",
        )
        self.assertEqual(omitted.next_agent, "beta")
        self.assertIsNone(omitted.unknown_next)

        # Leader name is outside report pool when pool is workers-only
        leader_as_next = turns.parse_leader_directive(
            "NEXT: boss\nSTATUS: CONTINUE\n",
            known_agents=["alpha", "beta"],
            default_next="alpha",
        )
        self.assertEqual(leader_as_next.unknown_next, "boss")
        self.assertIsNone(leader_as_next.next_agent)

    def test_leader_briefing_says_unknown_next_no_fallback(self) -> None:
        route = turns.LeaderHubRoute(
            leader="boss",
            workers=["a", "b"],
            order=["a", "b"],
        )
        prompt = turns.leader_briefing_prompt(
            turn=1,
            turns=2,
            step=1,
            steps=2,
            route=route,
            goal="g",
            workdir=Path("/repo"),
            notes_dir=Path("/notes"),
            default_next="a",
            last_agent=None,
            last_output="(empty)",
        )
        self.assertIn("no default fallback", prompt.lower())
        self.assertIn("one retry", prompt.lower())

    def test_leader_unknown_next_reprompt_lists_valid_names(self) -> None:
        prompt = turns.leader_unknown_next_reprompt(
            turn=1,
            turns=3,
            step=2,
            steps=3,
            leader="boss",
            invalid_next="ghost",
            workers=["agent-a", "agent-b", "agent-c"],
            default_next="agent-a",
        )
        self.assertIn("ghost", prompt)
        self.assertIn("agent-a, agent-b, agent-c", prompt)
        self.assertIn("only retry", prompt.lower())
        self.assertIn("no silent default fallback", prompt.lower())
        self.assertIn("NEXT:", prompt)

    def test_parse_leader_directive_after_unknown_retry(self) -> None:
        initial = turns.parse_leader_directive(
            "NEXT: ghost\nINSTRUCTION: bad\nSTATUS: CONTINUE\n",
            known_agents=["alpha", "beta"],
            default_next="alpha",
        )
        self.assertEqual(initial.unknown_next, "ghost")
        self.assertIsNone(initial.next_agent)

        # Valid retry → accept pool member; still not inventing default
        fixed = turns.parse_leader_directive_after_unknown_retry(
            initial,
            "NEXT: beta\nROLE: 実装役\nINSTRUCTION: ok\nSTATUS: CONTINUE\n",
            workers=["alpha", "beta"],
            default_next="alpha",
        )
        self.assertIsNone(fixed.unknown_next)
        self.assertEqual(fixed.next_agent, "beta")
        self.assertEqual(fixed.role, "実装役")

        # Still invalid → unknown_next stays; must NOT become default_next
        still_bad = turns.parse_leader_directive_after_unknown_retry(
            initial,
            "NEXT: spectre\nINSTRUCTION: still bad\nSTATUS: CONTINUE\n",
            workers=["alpha", "beta"],
            default_next="alpha",
        )
        self.assertEqual(still_bad.unknown_next, "spectre")
        self.assertIsNone(still_bad.next_agent)
        self.assertNotEqual(still_bad.next_agent, "alpha")

        # No unknown on initial → unchanged (no forced reparse)
        ok = turns.LeaderDirective(
            next_agent="alpha",
            instruction="x",
            status="CONTINUE",
            role=None,
            unknown_next=None,
        )
        same = turns.parse_leader_directive_after_unknown_retry(
            ok,
            "NEXT: beta\nSTATUS: CONTINUE\n",
            workers=["alpha", "beta"],
            default_next="alpha",
        )
        self.assertIs(same, ok)


    def test_parse_leader_directive_comma_wave(self) -> None:
        d = turns.parse_leader_directive(
            "NEXT: alpha, beta\nROLE: 調査\nINSTRUCTION: dig\nSTATUS: CONTINUE\n",
            known_agents=["alpha", "beta", "gamma"],
            default_next="alpha",
        )
        self.assertEqual(d.next_agent, "alpha")
        self.assertEqual(
            [(a.worker, a.role) for a in d.assignments],
            [("alpha", "調査"), ("beta", "調査")],
        )
        self.assertEqual(d.assignments[0].instruction, "dig")

    def test_parse_leader_directive_multi_block_wave(self) -> None:
        d = turns.parse_leader_directive(
            (
                "NEXT: alpha\nROLE: A\nINSTRUCTION: do A\n"
                "NEXT: beta\nROLE: B\nINSTRUCTION: do B\n"
                "STATUS: CONTINUE\n"
            ),
            known_agents=["alpha", "beta"],
            default_next="alpha",
        )
        self.assertEqual(
            [(a.worker, a.role, a.instruction) for a in d.assignments],
            [("alpha", "A", "do A"), ("beta", "B", "do B")],
        )

    def test_parse_leader_directive_wave_unknown_member(self) -> None:
        d = turns.parse_leader_directive(
            "NEXT: alpha, ghost\nSTATUS: CONTINUE\n",
            known_agents=["alpha", "beta"],
            default_next="alpha",
        )
        self.assertEqual(d.unknown_next, "ghost")
        self.assertEqual(d.assignments, [])
        self.assertIsNone(d.next_agent)

    def test_run_hub_assignment_wave_parallel_mock(self) -> None:
        calls: list[str] = []

        def fake_prompt_and_wait(
            herdr, target, text, *, timeout_ms, env=None, poll_seconds=1.0
        ):
            del herdr, text, timeout_ms, env, poll_seconds
            calls.append(f"prompt:{target}")

        def fake_read(
            herdr, target, *, source="detection", lines=80, max_chars=6000, env=None
        ):
            del herdr, source, lines, max_chars, env
            return f"screen-{target}"

        wave = [
            turns.HubAssignment("a", "RA", "ia"),
            turns.HubAssignment("b", "RB", "ib"),
        ]
        with mock.patch.object(
            turns, "prompt_and_wait", side_effect=fake_prompt_and_wait
        ), mock.patch.object(turns, "agent_read_text", side_effect=fake_read):
            results = turns.run_hub_assignment_wave(
                herdr="herdr",
                assignments=wave,
                build_prompt=lambda a: f"P:{a.worker}",
                timeout_ms=1000,
                dry_run=False,
            )
        self.assertEqual([a.worker for a, _ in results], ["a", "b"])
        self.assertEqual(results[0][1], "screen-a")
        self.assertEqual(set(calls), {"prompt:a", "prompt:b"})

    def test_format_wave_prior_summary(self) -> None:
        summary = turns.format_wave_prior_summary(
            [
                (turns.HubAssignment("a", "調査", "x"), "outA"),
                (turns.HubAssignment("b", "実装", "y"), "outB"),
            ]
        )
        self.assertIn("`a`", summary)
        self.assertIn("`b`", summary)
        self.assertIn("outA", summary)
        self.assertIn("調査", summary)

    def test_wants_leader_hub_and_nested_disabled(self) -> None:
        hub = self._ns(leader="boss", participants=["a"])
        hub.from_here = True
        setattr(hub, "self", False)
        self.assertTrue(turns.wants_leader_hub(hub))
        self.assertFalse(turns.wants_nested_pair(hub))

    def test_leader_briefing_mentions_roles_not_fixed(self) -> None:
        route = turns.LeaderHubRoute(
            leader="boss",
            workers=["a", "b"],
            order=["a", "b"],
        )
        prompt = turns.leader_briefing_prompt(
            turn=1,
            turns=3,
            step=1,
            steps=2,
            route=route,
            goal="ship feature",
            workdir=Path("/repo"),
            notes_dir=Path("/notes"),
            default_next="a",
            last_agent=None,
            last_output="(empty)",
        )
        self.assertIn("NOT fixed", prompt)
        self.assertIn("Report pool", prompt)
        self.assertIn("ROLE:", prompt)
        self.assertNotIn("project-leader", prompt.lower())

    def test_parse_leader_directive_optional_role(self) -> None:
        with_role = (
            "NEXT: alpha\n"
            "ROLE: 調査役\n"
            "INSTRUCTION: Inventory hub routing and report.\n"
            "STATUS: CONTINUE\n"
        )
        d = turns.parse_leader_directive(
            with_role,
            known_agents=["boss", "alpha", "beta"],
            default_next="beta",
        )
        self.assertEqual(d.next_agent, "alpha")
        self.assertEqual(d.role, "調査役")
        self.assertIn("Inventory hub routing", d.instruction or "")

        without = turns.parse_leader_directive(
            "NEXT: beta\nINSTRUCTION: just do the task\nSTATUS: CONTINUE\n",
            known_agents=["boss", "alpha", "beta"],
        )
        self.assertIsNone(without.role)
        self.assertEqual(without.next_agent, "beta")

    def test_prepend_role_to_instruction(self) -> None:
        self.assertEqual(
            turns.prepend_role_to_instruction("check the diff", "verifier"),
            "ROLE: verifier\ncheck the diff",
        )
        # Already leads with ROLE: — do not double-prepend
        self.assertEqual(
            turns.prepend_role_to_instruction(
                "ROLE: verifier\ncheck the diff", "verifier"
            ),
            "ROLE: verifier\ncheck the diff",
        )
        # Already leads with the role label
        self.assertEqual(
            turns.prepend_role_to_instruction("verifier: check", "verifier"),
            "verifier: check",
        )
        # No role → unchanged
        self.assertEqual(
            turns.prepend_role_to_instruction("check the diff", None),
            "check the diff",
        )
        self.assertEqual(
            turns.prepend_role_to_instruction("", "調査役"),
            "ROLE: 調査役",
        )

    def test_worker_assignment_prompt_reflects_role(self) -> None:
        with_role = turns.worker_assignment_prompt(
            turn=1,
            turns=3,
            step=1,
            steps=2,
            worker="agent-a",
            leader="boss",
            goal="ship",
            workdir=Path("/repo"),
            instruction="ROLE: 調査役\nDo the inventory.",
            role="調査役",
        )
        self.assertIn("Assigned ROLE: `調査役`", with_role)
        self.assertIn("ROLE: 調査役", with_role)
        self.assertIn("Do the inventory.", with_role)

        without = turns.worker_assignment_prompt(
            turn=1,
            turns=3,
            step=1,
            steps=2,
            worker="agent-a",
            leader="boss",
            goal="ship",
            workdir=Path("/repo"),
            instruction="Do the inventory.",
            role=None,
        )
        self.assertIn("whatever INSTRUCTION says", without)
        self.assertNotIn("Assigned ROLE:", without)



    def test_worker_assignment_prompt_includes_prior_handoff(self) -> None:
        step1 = turns.worker_assignment_prompt(
            turn=2,
            turns=3,
            step=1,
            steps=3,
            worker="agent-a",
            leader="boss",
            goal="handoff",
            workdir=Path("/repo"),
            instruction="ROLE: 調査役\nStart inventory.",
            role="調査役",
        )
        self.assertIn("--- Prior worker handoff ---", step1)
        self.assertIn("_(なし", step1)
        self.assertNotIn("Previous report:", step1)
        # ROLE path still intact on step 1
        self.assertIn("Assigned ROLE: `調査役`", step1)

        step2 = turns.worker_assignment_prompt(
            turn=2,
            turns=3,
            step=2,
            steps=3,
            worker="agent-b",
            leader="boss",
            goal="handoff",
            workdir=Path("/repo"),
            instruction="ROLE: 実装役\nImplement bind.",
            role="実装役",
            prior_agent="agent-a",
            prior_role="調査役",
            prior_summary="Found resolve_hub_targets needs label fallback.",
        )
        self.assertIn("--- Prior worker handoff ---", step2)
        self.assertIn("Previous report: `agent-a`", step2)
        self.assertIn("Previous ROLE: `調査役`", step2)
        self.assertIn(
            "Found resolve_hub_targets needs label fallback.",
            step2,
        )
        self.assertIn("Assigned ROLE: `実装役`", step2)
        self.assertIn("Implement bind.", step2)

    def test_summarize_prior_worker_handoff_prefers_notes_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "worker.md"
            notes.write_text(
                "# header\n" + ("old line\n" * 20) + "LATEST RESULT: bind done\n",
                encoding="utf-8",
            )
            summary = turns.summarize_prior_worker_handoff(
                screen_text="stale screen",
                notes_path=notes,
                max_chars=80,
            )
            self.assertIn("LATEST RESULT: bind done", summary)
            self.assertNotIn("stale screen", summary)
        # Fallback to screen when notes missing
        screen_only = turns.summarize_prior_worker_handoff(
            screen_text="screen evidence here",
            notes_path=Path("/no/such/file.md"),
        )
        self.assertIn("screen evidence here", screen_only)
        empty = turns.summarize_prior_worker_handoff()
        self.assertEqual(empty, "_(なし)_")




class TurnInitTests(unittest.TestCase):
    def test_parse_turn_init_names_basic_and_slash(self) -> None:
        self.assertEqual(
            turns.parse_turn_init_names("boss,agent-a,agent-b,agent-c"),
            ["boss", "agent-a", "agent-b", "agent-c"],
        )
        self.assertEqual(
            turns.parse_turn_init_names("/turn-init boss, a, b"),
            ["boss", "a", "b"],
        )
        self.assertEqual(
            turns.parse_turn_init_names(""),
            ["boss", "agent-a", "agent-b", "agent-c"],
        )
        self.assertEqual(
            turns.parse_turn_init_names("/turn-init"),
            list(turns.DEFAULT_TURN_INIT_NAMES),
        )
        self.assertEqual(
            turns.extract_turn_init_argv(["/turn-init"]),
            ("", False),
        )
        with self.assertRaises(ValueError):
            turns.parse_turn_init_names("only-one")
        self.assertEqual(len(turns.parse_turn_init_names("a,b,c,d,e")), 5)
        self.assertEqual(len(turns.parse_turn_init_names("a,b,c,d,e,f,g,h,i")), 9)
        self.assertEqual(
            turns.parse_turn_init_names("6"),
            ["boss", "agent-a", "agent-b", "agent-c", "agent-d", "agent-e"],
        )
        self.assertEqual(len(turns.parse_turn_init_names("9")), 9)
        self.assertEqual(
            turns.default_turn_init_names(28)[-1],
            "agent-aa",
        )
        with self.assertRaises(ValueError):
            turns.parse_turn_init_names("1")
        with self.assertRaises(ValueError):
            turns.parse_turn_init_names("a,a")

    def test_build_turn_init_assignments_visual_order(self) -> None:
        panes = [
            {"pane_id": "w1:p2", "rect": {"x": 10, "y": 0}},
            {"pane_id": "w1:p1", "rect": {"x": 0, "y": 0}},
            {"pane_id": "w1:p3", "rect": {"x": 0, "y": 10}},
        ]
        panes_sorted = sorted(panes, key=turns.pane_sort_key)
        assigns = turns.build_turn_init_assignments(
            panes_sorted, ["boss", "a", "b"]
        )
        self.assertEqual(
            assigns,
            [("w1:p1", "boss"), ("w1:p2", "a"), ("w1:p3", "b")],
        )
        with self.assertRaises(ValueError):
            turns.build_turn_init_assignments(panes_sorted[:1], ["boss", "a"])

    def test_require_turn_init_single_pane(self) -> None:
        self.assertEqual(
            turns.require_turn_init_single_pane(
                [{"pane_id": "w1:p1", "rect": {"x": 0, "y": 0}}]
            ),
            "w1:p1",
        )
        with self.assertRaises(ValueError) as ctx:
            turns.require_turn_init_single_pane(
                [
                    {"pane_id": "w1:p1", "rect": {"x": 0, "y": 0}},
                    {"pane_id": "w1:p2", "rect": {"x": 10, "y": 0}},
                ]
            )
        self.assertIn("single pane", str(ctx.exception))

    def test_extract_turn_init_argv_forms(self) -> None:
        self.assertEqual(
            turns.extract_turn_init_argv(["turn-init", "boss,a,b"]),
            ("boss,a,b", False),
        )
        self.assertEqual(
            turns.extract_turn_init_argv(["/turn-init", "boss,a,b", "--dry-run"]),
            ("boss,a,b", True),
        )
        self.assertEqual(
            turns.extract_turn_init_argv(["/turn-init=boss,a"]),
            ("boss,a", False),
        )
        self.assertIsNone(turns.extract_turn_init_argv(["--leader", "boss"]))

    def test_format_turn_init_launch_hint(self) -> None:
        hint = turns.format_turn_init_launch_hint(["boss", "a", "b"])
        self.assertIn("--leader boss", hint)
        self.assertIn("--participant a", hint)
        self.assertIn("--participant b", hint)

    def test_format_turn_init_usage(self) -> None:
        usage = turns.format_turn_init_usage(["boss", "agent-a", "agent-b"])
        self.assertIn("使い方:", usage)
        self.assertIn('/turn-run 3,"目的"', usage)
        self.assertIn("NEXT: <agent-a|agent-b>", usage)
        self.assertIn("並列", usage)
        self.assertIn("ROLE:", usage)
        self.assertIn("/auto-yes", usage)




class TurnRunTests(unittest.TestCase):
    def test_parse_turn_run_spec(self) -> None:
        self.assertEqual(
            turns.parse_turn_run_spec('3,"ship the feature"'),
            (3, "ship the feature"),
        )
        self.assertEqual(
            turns.parse_turn_run_spec("/turn-run 2,improve docs"),
            (2, "improve docs"),
        )
        self.assertEqual(
            turns.parse_turn_run_spec("turn-run 1,'x'"),
            (1, "x"),
        )
        with self.assertRaises(ValueError):
            turns.parse_turn_run_spec('0,"x"')
        with self.assertRaises(ValueError):
            turns.parse_turn_run_spec('3,""')

    def test_extract_turn_run_argv(self) -> None:
        self.assertEqual(
            turns.extract_turn_run_argv(["/turn-run", '3,"goal"']),
            ('3,"goal"', False, None),
        )
        spec, dry, notes = turns.extract_turn_run_argv(
            ["turn-run", "--dry-run", "--notes-dir", "/tmp/n", "2,abc"]
        )
        self.assertEqual(spec, "2,abc")
        self.assertTrue(dry)
        self.assertEqual(notes, Path("/tmp/n"))
        self.assertIsNone(turns.extract_turn_run_argv(["--leader", "boss"]))

    def test_build_turn_run_argv(self) -> None:
        argv = turns.build_turn_run_argv(
            leader="boss",
            reports=["a", "b"],
            turns=3,
            goal="g",
            workdir=Path("/repo"),
            notes_dir=Path("/notes"),
            daemon=True,
        )
        self.assertEqual(argv[0:2], ["--leader", "boss"])
        self.assertIn("--participant", argv)
        self.assertIn("a", argv)
        self.assertIn("--daemon", argv)
        self.assertIn("--goal=g", argv)

    def test_build_turn_run_argv_goal_with_leading_dash_parses(self) -> None:
        argv = turns.build_turn_run_argv(
            leader="boss",
            reports=["a"],
            turns=1,
            goal="--dry-run",
            workdir=Path("/repo"),
            notes_dir=Path("/notes"),
            daemon=False,
        )
        parsed = turns.build_parser().parse_args(argv)
        self.assertEqual(parsed.goal, "--dry-run")
        self.assertFalse(parsed.dry_run)

    def test_hub_target_name_prefers_agent_then_label(self) -> None:
        self.assertEqual(
            turns.hub_target_name(agent_name="boss", pane_label="label"),
            "boss",
        )
        self.assertEqual(
            turns.hub_target_name(agent_name=None, pane_label="agent-a"),
            "agent-a",
        )
        self.assertEqual(
            turns.hub_target_name(agent_name="  ", pane_label=" agent-b "),
            "agent-b",
        )
        self.assertIsNone(
            turns.hub_target_name(agent_name=None, pane_label=None)
        )
        self.assertIsNone(
            turns.hub_target_name(agent_name="", pane_label="  ")
        )

    def _fake_hub_json_factory(
        self,
        *,
        layout_panes: list[dict],
        agents: list[dict],
        labeled_panes: list[dict],
        renames: list[tuple[str, str]] | None = None,
    ):
        rename_log = renames if renames is not None else []

        def fake_herdr_json(herdr: str, argv: list[str], env=None) -> dict:
            del herdr, env
            if argv[:2] == ["pane", "layout"]:
                return {"result": {"layout": {"panes": layout_panes}}}
            if argv[:2] == ["agent", "list"]:
                return {"result": {"agents": agents}}
            if argv[:2] == ["pane", "list"]:
                return {"result": {"panes": labeled_panes}}
            if argv[:2] == ["agent", "rename"]:
                rename_log.append((argv[2], argv[3]))
                return {"ok": True}
            raise AssertionError(f"unexpected herdr_json {argv}")

        return fake_herdr_json

    def test_resolve_hub_targets_label_only(self) -> None:
        layout = [
            {"pane_id": "w1:p1", "rect": {"x": 0, "y": 0}},
            {"pane_id": "w1:p2", "rect": {"x": 10, "y": 0}},
            {"pane_id": "w1:p3", "rect": {"x": 0, "y": 10}},
        ]
        labeled = [
            {"pane_id": "w1:p1", "label": "boss"},
            {"pane_id": "w1:p2", "label": "agent-a"},
            {"pane_id": "w1:p3", "label": "agent-b"},
        ]
        fake = self._fake_hub_json_factory(
            layout_panes=layout, agents=[], labeled_panes=labeled
        )
        with (
            mock.patch.object(turns, "herdr_json", side_effect=fake),
            mock.patch.dict(os.environ, {"HERDR_PANE_ID": "w1:p1"}, clear=False),
        ):
            leader, reports = turns.resolve_hub_targets_from_current_tab("herdr")
        self.assertEqual(leader, "boss")
        self.assertEqual(reports, ["agent-a", "agent-b"])

    def test_resolve_hub_targets_agent_names(self) -> None:
        layout = [
            {"pane_id": "w1:p1", "rect": {"x": 0, "y": 0}},
            {"pane_id": "w1:p2", "rect": {"x": 10, "y": 0}},
        ]
        agents = [
            {"pane_id": "w1:p1", "name": "lead"},
            {"pane_id": "w1:p2", "name": "r1"},
        ]
        fake = self._fake_hub_json_factory(
            layout_panes=layout, agents=agents, labeled_panes=[]
        )
        with (
            mock.patch.object(turns, "herdr_json", side_effect=fake),
            mock.patch.dict(os.environ, {"HERDR_PANE_ID": "w1:p1"}, clear=False),
        ):
            leader, reports = turns.resolve_hub_targets_from_current_tab("herdr")
        self.assertEqual(leader, "lead")
        self.assertEqual(reports, ["r1"])

    def test_resolve_hub_targets_mixed_agent_and_label(self) -> None:
        layout = [
            {"pane_id": "w1:p1", "rect": {"x": 0, "y": 0}},
            {"pane_id": "w1:p2", "rect": {"x": 10, "y": 0}},
            {"pane_id": "w1:p3", "rect": {"x": 0, "y": 10}},
        ]
        # Leader has agent name; one report is label-only; one has both
        # (agent name wins over a different label).
        agents = [
            {"pane_id": "w1:p1", "name": "boss"},
            {"pane_id": "w1:p3", "name": "live-c"},
        ]
        labeled = [
            {"pane_id": "w1:p1", "label": "ignored-leader-label"},
            {"pane_id": "w1:p2", "label": "agent-a"},
            {"pane_id": "w1:p3", "label": "agent-c"},
        ]
        fake = self._fake_hub_json_factory(
            layout_panes=layout, agents=agents, labeled_panes=labeled
        )
        with (
            mock.patch.object(turns, "herdr_json", side_effect=fake),
            mock.patch.dict(os.environ, {"HERDR_PANE_ID": "w1:p1"}, clear=False),
        ):
            leader, reports = turns.resolve_hub_targets_from_current_tab("herdr")
        self.assertEqual(leader, "boss")
        self.assertEqual(reports, ["agent-a", "live-c"])

    def test_bind_pane_labels_to_agents_renames_mismatched(self) -> None:
        layout = [
            {"pane_id": "w1:p1", "rect": {"x": 0, "y": 0}},
            {"pane_id": "w1:p2", "rect": {"x": 10, "y": 0}},
            {"pane_id": "w1:p3", "rect": {"x": 0, "y": 10}},
        ]
        agents = [
            {"pane_id": "w1:p1", "name": "wrong-boss"},
            {"pane_id": "w1:p2", "name": "agent-a"},  # already matched
            # p3 live but empty name → should rename
            {"pane_id": "w1:p3", "name": ""},
        ]
        labeled = [
            {"pane_id": "w1:p1", "label": "boss"},
            {"pane_id": "w1:p2", "label": "agent-a"},
            {"pane_id": "w1:p3", "label": "agent-b"},
        ]
        renames: list[tuple[str, str]] = []
        fake = self._fake_hub_json_factory(
            layout_panes=layout,
            agents=agents,
            labeled_panes=labeled,
            renames=renames,
        )
        with mock.patch.object(turns, "herdr_json", side_effect=fake):
            bound = turns.bind_pane_labels_to_agents("herdr")
        self.assertEqual(bound, [("w1:p1", "boss"), ("w1:p3", "agent-b")])
        self.assertEqual(renames, [("w1:p1", "boss"), ("w1:p3", "agent-b")])




    def test_hub_duty_label_helpers(self) -> None:
        self.assertEqual(
            turns.format_hub_duty_label("cursor", "検証役"),
            "cursor/検証役",
        )
        self.assertEqual(turns.format_hub_duty_label("claude", None), "claude")
        self.assertEqual(
            turns.format_hub_duty_label("cursor", "a/b"),
            "cursor/a·b",
        )
        self.assertEqual(
            turns.hub_agent_kind({"agent": "claude-code"}),
            "claude",
        )
        self.assertEqual(
            turns.hub_agent_kind({"agent": "github-copilot"}),
            "copilot",
        )
        self.assertEqual(turns.hub_agent_kind({}), "agent")

    def test_map_hub_slots_and_kinds(self) -> None:
        layout = [
            {"pane_id": "w1:p1", "rect": {"x": 0, "y": 0}},
            {"pane_id": "w1:p2", "rect": {"x": 10, "y": 0}},
            {"pane_id": "w1:p3", "rect": {"x": 0, "y": 10}},
        ]
        agents = [
            {"pane_id": "w1:p1", "name": "boss", "agent": "cursor"},
            {"pane_id": "w1:p2", "name": "agent-a", "agent": "claude-code"},
            {"pane_id": "w1:p3", "name": "agent-b", "agent": "codex"},
        ]
        labeled = [
            {"pane_id": "w1:p1", "label": "boss"},
            {"pane_id": "w1:p2", "label": "agent-a"},
            {"pane_id": "w1:p3", "label": "agent-b"},
        ]
        fake = self._fake_hub_json_factory(
            layout_panes=layout,
            agents=agents,
            labeled_panes=labeled,
        )
        with mock.patch.object(turns, "herdr_json", side_effect=fake):
            slots = turns.map_hub_slots_to_panes(
                "herdr", ["boss", "agent-a", "agent-b"]
            )
            kinds = turns.map_hub_pane_kinds(
                "herdr", list(slots.values())
            )
        self.assertEqual(
            slots,
            {"boss": "w1:p1", "agent-a": "w1:p2", "agent-b": "w1:p3"},
        )
        self.assertEqual(kinds["w1:p2"], "claude")
        self.assertEqual(kinds["w1:p3"], "codex")

    def test_apply_and_restore_hub_duty_pane_labels(self) -> None:
        pane_renames: list[tuple[str, str]] = []

        def fake_run(herdr, argv, env=None, allow_empty=False):
            del herdr, env, allow_empty
            if argv[:2] == ["pane", "rename"]:
                pane_renames.append((argv[2], argv[3]))
                return None
            raise AssertionError(argv)

        with mock.patch.object(turns, "herdr_run", side_effect=fake_run):
            label = turns.apply_hub_duty_pane_label(
                "herdr",
                "w1:p2",
                kind="cursor",
                role="検証役",
            )
            self.assertEqual(label, "cursor/検証役")
            turns.restore_hub_slot_pane_labels(
                "herdr",
                {"agent-a": "w1:p2", "agent-b": "w1:p3"},
            )
        self.assertEqual(
            pane_renames,
            [
                ("w1:p2", "cursor/検証役"),
                ("w1:p2", "agent-a"),
                ("w1:p3", "agent-b"),
            ],
        )

    def test_leader_briefing_mentions_duty_pane_labels(self) -> None:
        route = turns.LeaderHubRoute(
            leader="boss",
            workers=["agent-a", "agent-b"],
            order=["agent-a", "agent-b"],
        )
        prompt = turns.leader_briefing_prompt(
            turn=1,
            turns=2,
            step=1,
            steps=2,
            route=route,
            goal="g",
            workdir=Path("/tmp"),
            notes_dir=Path("/tmp/notes"),
            default_next="agent-a",
            last_agent=None,
            last_output="(start)",
        )
        self.assertIn("slot names", prompt)
        self.assertIn("AI/role", prompt)


class AutoYesTests(unittest.TestCase):
    def test_looks_like_yes_proceed_prompt(self) -> None:
        sample = (
            "Parser skipped input between top-level statements\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
        )
        self.assertTrue(turns.looks_like_yes_proceed_prompt(sample))
        self.assertEqual(turns.auto_yes_keys_for_prompt(sample), ["1", "enter"])
        self.assertFalse(turns.looks_like_yes_proceed_prompt("just idle text"))
        yn = "Continue? [Y/n]"
        self.assertTrue(turns.looks_like_yes_proceed_prompt(yn))
        self.assertEqual(turns.auto_yes_keys_for_prompt(yn), ["y", "enter"])

    def test_extract_auto_yes_argv(self) -> None:
        self.assertEqual(turns.extract_auto_yes_argv(["/auto-yes"]), "toggle")
        self.assertEqual(turns.extract_auto_yes_argv(["auto-yes"]), "toggle")
        self.assertEqual(
            turns.extract_auto_yes_argv(["auto-yes", "status"]), "status"
        )
        self.assertEqual(turns.extract_auto_yes_argv(["auto-yes-watch"]), "watch")
        self.assertIsNone(turns.extract_auto_yes_argv(["/turn-init"]))

    def test_auto_yes_state_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "herdr" / "auto-yes.json"
            with mock.patch.object(turns, "auto_yes_state_path", return_value=fake):
                self.assertFalse(turns.is_auto_yes_enabled())
                turns.save_auto_yes_state(
                    {"enabled": True, "pid": 1, "log": "/tmp/x"}
                )
                self.assertTrue(turns.is_auto_yes_enabled())
                turns.save_auto_yes_state(
                    {"enabled": False, "pid": None, "log": None}
                )
                self.assertFalse(turns.is_auto_yes_enabled())




class LeaderHubOrgAndScheduleTests(unittest.TestCase):
    def setUp(self) -> None:
        # Keep mock hubs from checking or registering the invoking pane.
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("HERDR_PANE_ID", None)

    def test_role_catalog_lookup_and_modes(self) -> None:
        self.assertEqual(turns.lookup_hub_role("qa.review").mode, "read")
        self.assertEqual(turns.lookup_hub_role("開発部/実装").key, "dev.implement")
        self.assertEqual(turns.lookup_hub_role("コードレビュー").key, "qa.review")
        self.assertEqual(
            turns.lookup_hub_role("レビュー担当 [qa.review]").key, "qa.review"
        )
        self.assertIsNone(turns.lookup_hub_role("謎の役"))
        departments = {spec.department for spec in turns.HUB_ROLE_CATALOG}
        self.assertGreaterEqual(len(departments), 7)
        keys = [spec.key for spec in turns.HUB_ROLE_CATALOG]
        self.assertEqual(len(keys), len(set(keys)))
        chart = turns.format_hub_org_chart()
        self.assertIn("[開発部]", chart)
        self.assertIn("WRITE/serial", chart)
        self.assertIn("READ/parallel", chart)

    def test_resolve_assignment_mode_is_conservative(self) -> None:
        mode = turns.resolve_hub_assignment_mode
        self.assertEqual(mode("qa.review"), "read")
        self.assertEqual(mode("dev.implement"), "write")
        # Catalog write cannot be downgraded by MODE: read.
        self.assertEqual(mode("dev.implement", "read"), "write")
        # Catalog read can be upgraded to write.
        self.assertEqual(mode("qa.review", "write"), "write")
        self.assertEqual(mode("調査役"), "read")
        self.assertEqual(mode("実装役"), "write")
        self.assertEqual(mode("実装済みの確認"), "read")
        self.assertEqual(mode("謎の役"), "write")
        self.assertEqual(mode("謎の役", "read"), "read")
        self.assertEqual(mode(None, None, "Review the diff and report"), "read")
        self.assertEqual(mode(None), "write")

    def test_parse_directive_uses_last_marker_and_skips_templates(self) -> None:
        marker = turns.hub_directive_marker(1, 2)
        screen = (
            "> Turn 1/3 LEADER HUB (step 2/4).\n"
            f"Reply format — the first line must be `{marker}` on its own line\n"
            "  NEXT: <slot name>\n"
            "  ROLE: <org chart key, or short duty>\n"
            "  INSTRUCTION: <concrete task; may span lines>\n"
            "  STATUS: <CONTINUE|DONE|STOP|ESCALATE>\n"
            "HUB-DIRECTIVE T1-S1\n"
            "NEXT: c\nROLE: stale\nINSTRUCTION: stale step\nSTATUS: CONTINUE\n"
            f"⏺ {marker}\n"
            "  NEXT: a\n"
            "  ROLE: dev.implement\n"
            "  INSTRUCTION: implement parser\n"
            "    with tests\n"
            "  NEXT: b\n"
            "  ROLE: qa.review\n"
            "  MODE: read\n"
            "  INSTRUCTION: review step 1 diff\n"
            "  STATUS: CONTINUE\n"
        )
        d = turns.parse_leader_directive(
            screen, known_agents=["a", "b", "c"], default_next="a", marker=marker
        )
        self.assertTrue(d.marker_found)
        self.assertIsNone(d.unknown_next)
        self.assertEqual([x.worker for x in d.assignments], ["a", "b"])
        self.assertIn("with tests", d.assignments[0].instruction or "")
        self.assertEqual(d.assignments[1].requested_mode, "read")
        self.assertEqual(d.status, "CONTINUE")

    def test_parse_directive_without_marker_ignores_template_lines(self) -> None:
        screen = (
            "  NEXT: <slot name>\n"
            "  INSTRUCTION: <concrete task>\n"
            "**NEXT:** b\n"
            "- ROLE: qa.test-run\n"
            "INSTRUCTION: run tests\n"
            "STATUS: done\n"
        )
        d = turns.parse_leader_directive(
            screen, known_agents=["a", "b"], default_next="a", marker="HUB-DIRECTIVE T9-S9"
        )
        self.assertFalse(d.marker_found)
        self.assertEqual(d.next_agent, "b")
        self.assertEqual(d.role, "qa.test-run")
        self.assertEqual(d.status, "DONE")

    def test_canonicalize_sets_modes_and_plan_splits_wave(self) -> None:
        wave = turns.canonicalize_hub_assignments(
            [
                turns.HubAssignment("a", "dev.implement", "impl"),
                turns.HubAssignment("b", "qa.review", "review"),
                turns.HubAssignment("c", "docs.write", "docs"),
                turns.HubAssignment("d", "research.tech", "research"),
            ],
            workers=["a", "b", "c", "d"],
            goal="g",
        )
        self.assertEqual([w.mode for w in wave], ["write", "read", "write", "read"])
        writers, readers = turns.plan_hub_wave(wave)
        self.assertEqual([w.worker for w in writers], ["a", "c"])
        self.assertEqual([r.worker for r in readers], ["b", "d"])
        self.assertEqual(
            turns.describe_hub_wave_plan(wave),
            "serial(write): a → c | parallel(read): b, d",
        )

    def _run_wave_with_tracking(self, wave, *, fail_on=None):
        import threading
        import time as _time

        lock = threading.Lock()
        active: set[str] = set()
        events: list[tuple[str, str]] = []
        max_writers = [0]
        overlap = [False]
        modes = {a.worker: a.mode for a in wave}

        def fake_prompt_and_wait(herdr, target, text, *, timeout_ms, env=None, poll_seconds=1.0):
            del herdr, text, timeout_ms, env, poll_seconds
            with lock:
                active.add(target)
                events.append(("start", target))
                writers = [w for w in active if modes[w] != "read"]
                readers = [w for w in active if modes[w] == "read"]
                max_writers[0] = max(max_writers[0], len(writers))
                if writers and readers:
                    overlap[0] = True
            _time.sleep(0.05)
            with lock:
                active.discard(target)
                events.append(("end", target))
            if fail_on == target:
                raise RuntimeError(f"boom {target}")

        with mock.patch.object(
            turns, "prompt_and_wait", side_effect=fake_prompt_and_wait
        ), mock.patch.object(
            turns, "agent_read_text", side_effect=lambda h, t, **k: f"screen-{t}"
        ), mock.patch.object(turns, "interrupt_agent_if_busy"):  # never touch a real herdr
            results = turns.run_hub_assignment_wave(
                herdr="herdr",
                assignments=wave,
                build_prompt=lambda a: f"P:{a.worker}",
                timeout_ms=1000,
                dry_run=False,
            )
        return results, events, max_writers[0], overlap[0]

    def test_wave_serializes_writers_and_parallelizes_readers(self) -> None:
        wave = [
            turns.HubAssignment("a", "dev.implement", "i", mode="write"),
            turns.HubAssignment("b", "qa.review", "r", mode="read"),
            turns.HubAssignment("c", "dev.test-impl", "t", mode="write"),
            turns.HubAssignment("d", "sec.audit", "s", mode="read"),
        ]
        results, events, max_writers, overlap = self._run_wave_with_tracking(wave)
        self.assertEqual([a.worker for a, _ in results], ["a", "b", "c", "d"])
        self.assertEqual(results[2][1], "screen-c")
        self.assertEqual(max_writers, 1)
        self.assertTrue(overlap)
        # Writer order preserved: a finishes before c starts.
        self.assertLess(events.index(("end", "a")), events.index(("start", "c")))

    def test_wave_unknown_mode_is_serial(self) -> None:
        wave = [turns.HubAssignment("a", "x", "i"), turns.HubAssignment("b", "y", "j")]
        _, _, max_writers, _ = self._run_wave_with_tracking(wave)
        self.assertEqual(max_writers, 1)

    def test_wave_writer_failure_skips_later_writers(self) -> None:
        wave = [
            turns.HubAssignment("a", "dev.implement", "i", mode="write"),
            turns.HubAssignment("c", "dev.bugfix", "f", mode="write"),
            turns.HubAssignment("b", "qa.review", "r", mode="read"),
        ]
        results, events, _, _ = self._run_wave_with_tracking(wave, fail_on="a")
        by_worker = {a.worker: text for a, text in results}
        self.assertTrue(by_worker["a"].startswith("(FAILED: RuntimeError: boom a)"))
        self.assertTrue(by_worker["c"].startswith("(SKIPPED"))
        self.assertEqual(by_worker["b"], "screen-b")
        self.assertNotIn(("start", "c"), events)
        self.assertTrue(turns.hub_result_failed(by_worker["c"]))

    def test_wave_stop_request_propagates(self) -> None:
        wave = [
            turns.HubAssignment("a", "dev.implement", "i", mode="write"),
            turns.HubAssignment("b", "qa.review", "r", mode="read"),
        ]

        def stop(*args, **kwargs):
            raise turns.HubStopRequested("stop")

        with mock.patch.object(turns, "prompt_and_wait", side_effect=stop), \
                mock.patch.object(turns, "agent_read_text", return_value="x"):
            with self.assertRaises(turns.HubStopRequested):
                turns.run_hub_assignment_wave(
                    herdr="herdr", assignments=wave,
                    build_prompt=lambda a: "p", timeout_ms=10, dry_run=False,
                )

    def test_wave_prefers_fresh_report_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = {w: Path(tmp) / f"{w}_REPORT.md" for w in ("a", "b")}
            stale = paths["b"]
            stale.write_text("stale report", encoding="utf-8")

            def fake_prompt(herdr, target, text, *, timeout_ms, env=None, poll_seconds=1.0):
                if target == "a":
                    paths["a"].write_text("RESULT: done A", encoding="utf-8")

            wave = [
                turns.HubAssignment("a", "dev.implement", "i", mode="write"),
                turns.HubAssignment("b", "qa.review", "r", mode="read"),
            ]
            with mock.patch.object(turns, "prompt_and_wait", side_effect=fake_prompt), \
                    mock.patch.object(turns, "agent_read_text", return_value="screen-b"):
                results = turns.run_hub_assignment_wave(
                    herdr="herdr", assignments=wave, build_prompt=lambda a: "p",
                    timeout_ms=10, dry_run=False,
                    report_path_for=lambda a: paths[a.worker],
                )
            by_worker = {a.worker: text for a, text in results}
            self.assertIn("RESULT: done A", by_worker["a"])
            # Stale report is deleted before prompting → screen fallback.
            self.assertIn("no report file", by_worker["b"])
            self.assertIn("screen-b", by_worker["b"])
            self.assertFalse(stale.exists())

    def test_wave_summary_caps_each_member(self) -> None:
        results = [
            (turns.HubAssignment("a", "dev.implement", "x", mode="write"), "A" * 20_000 + "\nA-END"),
            (turns.HubAssignment("b", "qa.review", "y", mode="read"), "B-START\n" + "B" * 50 + "\nB-END"),
        ]
        summary = turns.format_wave_prior_summary(results, max_chars=4_000)
        self.assertIn("A-END", summary)
        self.assertIn("B-END", summary)
        self.assertIn("MODE `read`", summary)
        self.assertLess(len(summary), 4_500)

    def test_wave_summary_total_stays_within_cap_for_large_waves(self) -> None:
        for n in (8, 20):
            results = [
                (
                    turns.HubAssignment(
                        f"w{i}", "dev.implement", "x", mode="write"
                    ),
                    "X" * 20_000,
                )
                for i in range(n)
            ]
            summary = turns.format_wave_prior_summary(
                results, max_chars=turns.HUB_LEADER_EVIDENCE_MAX_CHARS
            )
            bodies = []
            for block in summary.split("\n\n"):
                body = block.split("\n", 1)[1] if "\n" in block else ""
                bodies.append(body)
            self.assertEqual(len(bodies), n)
            # Screen tails share the 9_000 budget. Truncation markers add a
            # few characters per worker; a 1_200 floor would make 20 workers
            # exceed 24_000 characters.
            marker = len("…(truncated)\n")
            self.assertLessEqual(
                sum(len(body) for body in bodies),
                turns.HUB_LEADER_EVIDENCE_MAX_CHARS + n * marker,
            )
            self.assertLess(sum(len(body) for body in bodies), n * 1_200)
            self.assertTrue(all(body for body in bodies))

    def test_worker_prompt_mode_contract(self) -> None:
        common = dict(
            turn=1, turns=2, step=1, steps=4, worker="b", leader="boss",
            goal="g", workdir=Path("/repo"), instruction="ROLE: qa.review\nreview",
        )
        read = turns.worker_assignment_prompt(role="qa.review", mode="read", **common)
        self.assertIn("READ-ONLY", read)
        self.assertIn("品質保証部", read)
        write = turns.worker_assignment_prompt(role="dev.implement", mode="write", **common)
        self.assertIn("only report allowed to edit", write)

    def test_leader_briefing_has_org_chart_marker_and_rules(self) -> None:
        route = turns.LeaderHubRoute(leader="boss", workers=["a", "b"], order=["a", "b"])
        prompt = turns.leader_briefing_prompt(
            turn=2, turns=3, step=3, steps=4, route=route, goal="g",
            workdir=Path("/repo"), notes_dir=Path("/notes"), default_next="a",
            last_agent=None, last_output="",
        )
        self.assertIn("`HUB-DIRECTIVE T2-S3`", prompt)
        self.assertIn("dev.implement", prompt)
        self.assertIn("ONE AT A TIME", prompt)
        self.assertIn("PARALLEL", prompt)
        # The echoed prompt itself must not parse as a directive.
        d = turns.parse_leader_directive(
            prompt, known_agents=["a", "b"], default_next=None,
            marker=turns.hub_directive_marker(2, 3),
        )
        self.assertFalse(d.marker_found)
        self.assertIsNone(d.unknown_next)
        self.assertEqual(d.assignments, [])

    def test_steps_per_turn_resolution(self) -> None:
        self.assertEqual(turns.resolve_hub_steps_per_turn(None, 3), 4)
        self.assertEqual(turns.resolve_hub_steps_per_turn(None, 6), 6)
        self.assertEqual(turns.resolve_hub_steps_per_turn(None, 13), 13)
        self.assertEqual(turns.resolve_hub_steps_per_turn(2, 6), 2)
        self.assertEqual(turns.resolve_hub_steps_per_turn(13, 13), 13)
        with self.assertRaises(RuntimeError):
            turns.resolve_hub_steps_per_turn(13, 3)
        with self.assertRaises(RuntimeError):
            turns.resolve_hub_steps_per_turn(0, 3)

    def test_split_tab_for_turn_init_grids(self) -> None:
        self.assertEqual(turns.turn_init_grid_columns(2), 2)
        self.assertEqual(turns.turn_init_grid_columns(5), 3)
        self.assertEqual(turns.turn_init_grid_columns(8), 4)
        self.assertEqual(turns.turn_init_grid_columns(9), 5)
        for count, expected_splits in [
            (2, 1), (3, 2), (4, 3), (5, 4), (6, 5), (8, 7), (9, 8),
        ]:
            calls: list[tuple[str, str, float | None]] = []
            counter = [0]

            def fake_split(herdr, pane_id, direction, *, env=None, ratio=None):
                del herdr, env
                counter[0] += 1
                calls.append((pane_id, direction, ratio))
                return f"p{counter[0]}"

            with mock.patch.object(
                turns,
                "read_current_tab_layout",
                return_value={"area": {"width": 200, "height": 48}, "panes": []},
            ), mock.patch.object(turns, "split_pane", side_effect=fake_split):
                turns.split_tab_for_turn_init("herdr", "root", count)
            self.assertEqual(len(calls), expected_splits, count)
            cols = turns.turn_init_grid_columns(count)
            rights = [c for c in calls if c[1] == "right"]
            downs = [c for c in calls if c[1] == "down"]
            self.assertEqual(len(rights), cols - 1)
            self.assertEqual(len(downs), count - cols)
            if cols == 4:
                self.assertAlmostEqual(rights[0][2], 0.25)
                self.assertAlmostEqual(rights[1][2], 1 / 3)
                self.assertIsNone(rights[2][2])
            if cols == 5:
                self.assertAlmostEqual(rights[0][2], 0.2)
                self.assertAlmostEqual(rights[1][2], 0.25)
                self.assertAlmostEqual(rights[2][2], 1 / 3)
                self.assertIsNone(rights[3][2])

    def test_split_tab_for_turn_init_refuses_narrow_or_short_tab(self) -> None:
        with mock.patch.object(
            turns,
            "read_current_tab_layout",
            return_value={"area": {"width": 80, "height": 40}, "panes": []},
        ), mock.patch.object(turns, "split_pane") as split:
            with self.assertRaises(ValueError) as raised:
                turns.split_tab_for_turn_init("herdr", "root", 9)
            self.assertIn("20", str(raised.exception))
            split.assert_not_called()
        with mock.patch.object(
            turns,
            "read_current_tab_layout",
            return_value={"area": {"width": 200, "height": 12}, "panes": []},
        ), mock.patch.object(turns, "split_pane") as split:
            with self.assertRaises(ValueError) as raised:
                turns.split_tab_for_turn_init("herdr", "root", 4)
            self.assertIn("tall", str(raised.exception))
            split.assert_not_called()
        self.assertIsNone(turns.turn_init_split_size_error(200, 48, 9))
        self.assertIsNotNone(turns.turn_init_split_size_error(80, 40, 9))

    def test_run_leader_hub_turns_end_to_end_mock(self) -> None:
        leader_replies = [
            (
                "HUB-DIRECTIVE T1-S1\n"
                "NEXT: a\nROLE: dev.implement\nINSTRUCTION: implement X\n"
                "NEXT: b\nROLE: qa.review\nINSTRUCTION: review previous work\n"
                "STATUS: CONTINUE\n"
            ),
            "HUB-DIRECTIVE T1-S2\nSTATUS: DONE\nINSTRUCTION: goal met\n",
        ]
        prompts: list[tuple[str, str]] = []

        def fake_prompt(herdr, target, text, *, timeout_ms, env=None, poll_seconds=1.0):
            prompts.append((target, text))

        def fake_read(herdr, target, **kwargs):
            if target == "boss":
                return leader_replies.pop(0)
            return f"{target} finished"

        args = argparse.Namespace(
            herdr="herdr", dry_run=False, goal="ship X", timeout_ms=1000,
            steps_per_turn=None, acceptance=None,
        )
        route = turns.LeaderHubRoute(leader="boss", workers=["a", "b"], order=["a", "b"])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            turns, "prompt_and_wait", side_effect=fake_prompt
        ), mock.patch.object(
            turns, "agent_read_text", side_effect=fake_read
        ), mock.patch.object(
            turns, "map_hub_slots_to_panes", side_effect=RuntimeError("no panes")
        ), mock.patch.object(turns, "notify_herdr"):
            notes = Path(tmp)
            code = turns.run_leader_hub_turns(
                args, workdir=Path(tmp), notes_dir=notes, start_turn=1,
                end_turn=2, route=route,
            )
            self.assertEqual(code, 0)
            complete = (notes / "COMPLETE.md").read_text(encoding="utf-8")
            self.assertIn("status: DONE", complete)
            hub_log = (notes / "TURN1_HUB.md").read_text(encoding="utf-8")
            self.assertIn("serial(write): a | parallel(read): b", hub_log)
            self.assertIn("Stopped: leader STATUS: DONE", hub_log)
            self.assertFalse((notes / "TURN2_HUB.md").exists())
        worker_prompts = {t: p for t, p in prompts if t != "boss"}
        self.assertIn("MODE: write", worker_prompts["a"])
        self.assertIn("READ-ONLY", worker_prompts["b"])
        self.assertIn("TURN1_WORKER_a_STEP1_REPORT.md", worker_prompts["a"])
        leader_prompts = [p for t, p in prompts if t == "boss"]
        self.assertIn("--- Org chart", leader_prompts[0])
        self.assertNotIn("--- Org chart", leader_prompts[1])
        self.assertIn("dev.implement(W)", leader_prompts[1])
        second_leader = [p for t, p in prompts if t == "boss"][1]
        self.assertIn("a finished", second_leader)
        self.assertIn("b finished", second_leader)

    def test_run_leader_hub_turns_worker_timeout_goes_to_leader(self) -> None:
        prompts: list[tuple[str, str]] = []
        replies = [
            "HUB-DIRECTIVE T1-S1\nNEXT: a\nROLE: dev.implement\nINSTRUCTION: x\n",
            "HUB-DIRECTIVE T1-S2\nSTATUS: STOP\n",
        ]

        def fake_prompt(herdr, target, text, *, timeout_ms, env=None, poll_seconds=1.0):
            prompts.append((target, text))
            if target == "a":
                raise TimeoutError("slow")

        def fake_read(herdr, target, **kwargs):
            return replies.pop(0) if target == "boss" else "partial work"

        args = argparse.Namespace(
            herdr="herdr", dry_run=False, goal="g", timeout_ms=1000,
            steps_per_turn=2, acceptance=None,
        )
        route = turns.LeaderHubRoute(leader="boss", workers=["a"], order=["a"])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            turns, "prompt_and_wait", side_effect=fake_prompt
        ), mock.patch.object(turns, "agent_read_text", side_effect=fake_read), \
                mock.patch.object(
                    turns, "map_hub_slots_to_panes", side_effect=RuntimeError("no panes")
                ), mock.patch.object(turns, "interrupt_agent_if_busy"), \
                mock.patch.object(turns, "notify_herdr") as notify:
            notes = Path(tmp)
            code = turns.run_leader_hub_turns(
                args, workdir=Path(tmp), notes_dir=notes, start_turn=1,
                end_turn=1, route=route,
            )
            self.assertEqual(code, 0)
            log = (notes / "TURN1_HUB.md").read_text(encoding="utf-8")
            self.assertIn("WORKER_FAILED `a`", log)
            self.assertFalse((notes / turns.HUB_PID_NAME).exists())
        second_leader = [p for t, p in prompts if t == "boss"][1]
        self.assertIn("(FAILED: TimeoutError: slow)", second_leader)
        self.assertIn("partial work", second_leader)
        notify.assert_called()

    def test_run_leader_hub_turns_writes_log_on_leader_timeout(self) -> None:
        def fake_prompt(herdr, target, text, *, timeout_ms, env=None, poll_seconds=1.0):
            if target == "a":
                raise TimeoutError("slow")

        def fake_read(herdr, target, **kwargs):
            return "HUB-DIRECTIVE T1-S1\nNEXT: a\nROLE: dev.implement\nINSTRUCTION: x\n"

        args = argparse.Namespace(
            herdr="herdr", dry_run=False, goal="g", timeout_ms=1000,
            steps_per_turn=1, acceptance=None,
        )
        route = turns.LeaderHubRoute(leader="boss", workers=["a"], order=["a"])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            turns, "prompt_and_wait", side_effect=fake_prompt
        ), mock.patch.object(
            turns, "agent_read_text", side_effect=fake_read
        ), mock.patch.object(
            turns, "map_hub_slots_to_panes", side_effect=RuntimeError("no panes")
        ):
            notes = Path(tmp)
            with mock.patch.object(turns, "notify_herdr") as notify, \
                    mock.patch.object(
                        turns, "agent_read_text",
                        side_effect=TimeoutError("leader slow"),
                    ):
                with self.assertRaises(TimeoutError):
                    turns.run_leader_hub_turns(
                        args, workdir=Path(tmp), notes_dir=notes, start_turn=1,
                        end_turn=1, route=route,
                    )
            log = (notes / "TURN1_HUB.md").read_text(encoding="utf-8")
            self.assertIn("Turn 1 leader hub", log)
            self.assertIn("エラー", notify.call_args[0][1])
            self.assertFalse((notes / turns.HUB_PID_NAME).exists())


class AgentSafetyTests(unittest.TestCase):
    def test_prepare_agent_skips_esc_while_working_or_blocked(self) -> None:
        for status, expect_esc in [("working", False), ("blocked", False), ("idle", True)]:
            with mock.patch.object(
                turns, "agent_status", return_value=status
            ), mock.patch.object(turns, "agent_send_keys") as keys, mock.patch.object(
                turns.time, "sleep"
            ):
                turns.prepare_agent("herdr", "a")
            self.assertEqual(keys.called, expect_esc, status)

    def test_prepare_agent_never_moves_the_users_view(self) -> None:
        # agent/pane/tab/workspace focus would switch the user's screen to the
        # target's workspace while they work elsewhere.
        sent: list[list[str]] = []

        def fake_json(herdr, args, env=None):
            sent.append(list(args))
            if args[:2] == ["agent", "get"]:
                return {"result": {"agent": {"agent_status": "idle"}}}
            return {}

        for clear_input in (True, False):
            with mock.patch.object(turns, "herdr_json", side_effect=fake_json), \
                    mock.patch.object(turns.time, "sleep"):
                turns.prepare_agent("herdr", "w2:p1", clear_input=clear_input)
        self.assertIn(["agent", "send-keys", "w2:p1", "esc"], sent)
        self.assertFalse(any("focus" in args for args in sent), sent)
        self.assertFalse(hasattr(turns, "agent_focus"))

    def test_auto_yes_refuses_dangerous_and_sends_no_esc(self) -> None:
        danger = "Do you want to proceed?\n  rm -rf build/\n❯ 1. Yes\n  2. No\n"
        safe = "Do you want to proceed?\n  cargo test\n❯ 1. Yes\n  2. No\n"
        self.assertTrue(turns.auto_yes_dangerous_match(danger))
        self.assertTrue(turns.auto_yes_dangerous_match("git push origin main --force"))
        self.assertIsNone(turns.auto_yes_dangerous_match(safe))
        with mock.patch.object(turns, "agent_read_text", return_value=danger), \
                mock.patch.object(turns, "agent_send_keys") as keys:
            self.assertFalse(turns.try_auto_yes_for_target("herdr", "a", force=True))
            keys.assert_not_called()
        with mock.patch.object(turns, "agent_read_text", return_value=safe), \
                mock.patch.object(turns, "agent_send_keys") as keys:
            self.assertTrue(turns.try_auto_yes_for_target("herdr", "a", force=True))
            keys.assert_called_once_with("herdr", "a", "1", "enter", env=None)


class TurnSpawnTests(unittest.TestCase):
    def test_extract_turn_spawn_argv(self) -> None:
        self.assertIsNone(turns.extract_turn_spawn_argv(["turn-run", "3,x"]))
        opts = turns.extract_turn_spawn_argv(
            [
                "turn-spawn", '3,"ship it"', "--reports", "5",
                "--agent-arg=--model", "--agent-arg", "opus",
                "--notes-dir", "/tmp/n", "--kind=codex", "--dry-run",
            ]
        )
        self.assertEqual(opts["spec"], '3,"ship it"')
        self.assertEqual(opts["reports"], "5")
        self.assertEqual(opts["kind"], "codex")
        self.assertEqual(opts["agent_args"], ["--model", "opus"])
        self.assertEqual(opts["notes_dir"], Path("/tmp/n"))
        self.assertTrue(opts["dry_run"])

    def test_reports_and_default_args(self) -> None:
        self.assertEqual(turns.parse_turn_spawn_reports(None), 3)
        self.assertEqual(turns.parse_turn_spawn_reports("7"), 7)
        self.assertEqual(turns.parse_turn_spawn_reports("8"), 8)
        for bad in ("0", "x"):
            with self.assertRaises(ValueError):
                turns.parse_turn_spawn_reports(bad)
        self.assertEqual(turns.hub_spawn_agent_args("cursor", None), ["--yolo"])
        self.assertEqual(
            turns.hub_spawn_agent_args("claude", []), ["--dangerously-skip-permissions"]
        )
        self.assertEqual(turns.hub_spawn_agent_args("opencode", None), [])
        self.assertEqual(turns.hub_spawn_agent_args("codex", None), ["--full-auto"])
        self.assertEqual(turns.hub_spawn_agent_args("claude", ["--x"]), ["--x"])

    def test_start_report_agent_retries_busy_shell_only(self) -> None:
        calls: list[list[str]] = []
        busy = RuntimeError(
            "`herdr agent start agent-a --kind claude --pane p2 --timeout 300000` "
            'exited 1: {"error":{"code":"agent_pane_busy","message":"pane p2 is '
            'not an available shell"},"id":"x"}'
        )
        outcomes = [busy, None]

        def fake_json(herdr, cmd, env=None):
            calls.append(cmd)
            outcome = outcomes.pop(0)
            if outcome:
                raise outcome
            return {}

        with mock.patch.object(turns, "herdr_json", side_effect=fake_json), \
                mock.patch.object(turns.time, "sleep"):
            turns.start_report_agent(
                "herdr", name="agent-a", kind="claude", pane_id="p2",
                agent_args=["--dangerously-skip-permissions"],
            )
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            calls[0][-2:], ["--", "--dangerously-skip-permissions"]
        )
        self.assertIn("--timeout", calls[0])
        with mock.patch.object(
            turns,
            "herdr_json",
            side_effect=RuntimeError(
                "`herdr agent start agent-a --timeout 300000` exited 1: "
                '{"error":{"code":"agent_name_taken","message":"taken"}}'
            ),
        ) as hj, mock.patch.object(turns.time, "sleep"):
            with self.assertRaises(RuntimeError):
                turns.start_report_agent(
                    "herdr", name="agent-a", kind="claude", pane_id="p2", agent_args=[]
                )
            self.assertEqual(hj.call_count, 1)

    def _run_spawn(
        self,
        *,
        start_side_effect=None,
        agent_kind="claude",
        panes_before=1,
        server_agents=None,
        main_code=0,
    ):
        layouts = [
            [{"pane_id": f"p{i}", "rect": {"x": 0, "y": i}} for i in range(1, panes_before + 1)],
            [
                {"pane_id": "p1", "rect": {"x": 0, "y": 0}},
                {"pane_id": "p2", "rect": {"x": 10, "y": 0}},
                {"pane_id": "p3", "rect": {"x": 0, "y": 5}},
                {"pane_id": "p4", "rect": {"x": 10, "y": 5}},
            ],
        ]
        started: list[tuple[str, str, str, list[str]]] = []

        def fake_start(herdr, *, name, kind, pane_id, agent_args, env=None):
            if start_side_effect:
                start_side_effect(name)
            started.append((name, kind, pane_id, list(agent_args)))

        agents = {"p1": {"agent": agent_kind}} if agent_kind else {}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, {"HERDR_PANE_ID": "p1"}
        ), mock.patch.object(
            turns,
            "list_current_tab_panes_visual",
            side_effect=lambda *a, **k: layouts.pop(0) if len(layouts) > 1 else layouts[0],
        ), mock.patch.object(
            turns,
            "list_server_agent_names",
            return_value=server_agents if server_agents is not None else {"x": "p1"},
        ), mock.patch.object(
            turns, "list_pane_labels_by_id", return_value={}
        ), mock.patch.object(
            turns, "list_agents_by_pane", return_value=agents
        ), mock.patch.object(turns, "split_tab_for_turn_init") as split, \
                mock.patch.object(turns, "herdr_run") as run, \
                mock.patch.object(turns, "try_agent_rename") as rename, \
                mock.patch.object(turns, "start_report_agent", side_effect=fake_start), \
                mock.patch.object(
                    turns, "resolve_hub_targets_from_current_tab",
                    return_value=("boss", ["agent-a", "agent-b", "agent-c"]),
                ), mock.patch.object(turns, "main", return_value=main_code) as main, \
                mock.patch.object(turns, "notify_herdr") as notify:
            code = turns.run_turn_spawn(
                herdr="herdr", spec_raw='2,"goal"', reports_raw="3",
                notes_dir=Path(tmp) / "notes",
            )
            log = (Path(tmp) / "notes" / turns.TURN_SPAWN_LOG_NAME)
            log_text = log.read_text(encoding="utf-8") if log.exists() else ""
        self.last_notify = notify
        return code, split, run, rename, started, main, log_text

    def test_run_turn_spawn_splits_starts_same_kind_and_runs_hub(self) -> None:
        code, split, run, rename, started, main, log = self._run_spawn()
        self.assertEqual(code, 0)
        split.assert_called_once()
        self.assertEqual(split.call_args[0][2], 4)
        renamed = [c[0][1][3] for c in run.call_args_list]
        self.assertEqual(renamed, ["boss", "agent-a", "agent-b", "agent-c"])
        rename.assert_called_once_with("herdr", "p1", "boss", env=None)
        self.assertEqual(
            sorted(started),
            [
                ("agent-a", "claude", "p2", ["--dangerously-skip-permissions"]),
                ("agent-b", "claude", "p3", ["--dangerously-skip-permissions"]),
                ("agent-c", "claude", "p4", ["--dangerously-skip-permissions"]),
            ],
        )
        argv = main.call_args[0][0]
        self.assertIn("--daemon", argv)
        self.assertEqual(argv[:2], ["--leader", "boss"])
        self.assertIn("starting hub", log)

    def test_run_turn_spawn_stops_when_a_report_fails(self) -> None:
        def fail_b(name):
            if name == "agent-b":
                raise RuntimeError("agent start agent-b failed: timed out")

        code, _, run, _, _, main, log = self._run_spawn(start_side_effect=fail_b)
        self.assertEqual(code, 1)
        main.assert_not_called()
        self.assertIn("agent-b", log)
        closed = [c[0][1] for c in run.call_args_list if c[0][1][:2] == ["pane", "close"]]
        self.assertEqual([c[2] for c in closed], ["p2", "p3", "p4"])
        self.assertEqual(
            self.last_notify.call_args[0][1], "ターン制を開始できませんでした"
        )

    def test_run_turn_spawn_avoids_agent_names_taken_elsewhere(self) -> None:
        code, _split, _run, rename, started, _main, _log = self._run_spawn(
            server_agents={"x": "p1", "boss": "p9", "agent-a": "p8"}
        )
        self.assertEqual(code, 0)
        rename.assert_called_once_with("herdr", "p1", "boss-2", env=None)
        self.assertEqual(
            sorted(name for name, *_ in started), ["agent-a-2", "agent-b", "agent-c"]
        )

    def test_run_turn_spawn_rolls_back_when_hub_fails(self) -> None:
        code, _split, run, _rename, _started, main, _log = self._run_spawn(main_code=2)
        self.assertEqual(code, 2)
        main.assert_called_once()
        closed = [c[0][1][2] for c in run.call_args_list if c[0][1][:2] == ["pane", "close"]]
        self.assertEqual(closed, ["p2", "p3", "p4"])

    def test_unique_agent_names(self) -> None:
        self.assertEqual(
            turns.unique_agent_names(["boss", "agent-a"], {"boss", "boss-2"}),
            ["boss-3", "agent-a"],
        )

    def test_herdr_error_code(self) -> None:
        err = RuntimeError('`x --timeout 1` exited 1: {"error":{"code":"agent_pane_busy"}}')
        self.assertEqual(turns.herdr_error_code(err), "agent_pane_busy")
        self.assertIsNone(turns.herdr_error_code(RuntimeError("boom")))

    def test_run_turn_spawn_requires_agent_and_single_pane(self) -> None:
        code, split, *_rest, log = self._run_spawn(agent_kind=None)
        self.assertEqual(code, 2)
        split.assert_not_called()
        self.assertIn("no AI agent detected", log)
        code, split, *_ = self._run_spawn(panes_before=2)
        self.assertEqual(code, 2)
        split.assert_not_called()


class HubStopAndSnapshotTests(unittest.TestCase):

    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, {"HERDR_PANE_ID": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
    def test_turn_stop_signals_recorded_runner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            with mock.patch.object(turns, "notify_herdr"):
                self.assertEqual(turns.run_turn_stop(herdr="herdr", notes_dir=notes), 1)
                (notes / turns.HUB_PID_NAME).write_text('{"pid": 4242}', encoding="utf-8")
                with mock.patch.object(turns, "_pid_runs_turns_runner", return_value=True), \
                        mock.patch.object(turns.os, "kill") as kill:
                    self.assertEqual(
                        turns.run_turn_stop(herdr="herdr", notes_dir=notes), 0
                    )
                kill.assert_called_once_with(4242, turns.signal.SIGTERM)
                with mock.patch.object(turns, "_pid_runs_turns_runner", return_value=False):
                    self.assertEqual(
                        turns.run_turn_stop(herdr="herdr", notes_dir=notes), 1
                    )
                self.assertFalse((notes / turns.HUB_PID_NAME).exists())

    def test_hub_pid_roundtrip_only_clears_own_pid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            turns.write_hub_pid(notes, leader="boss")
            turns.clear_hub_pid(notes)
            self.assertFalse((notes / turns.HUB_PID_NAME).exists())
            (notes / turns.HUB_PID_NAME).write_text('{"pid": 1}', encoding="utf-8")
            turns.clear_hub_pid(notes)
            self.assertTrue((notes / turns.HUB_PID_NAME).exists())

    def test_prompt_and_wait_honors_stop_flag(self) -> None:
        turns._HUB_STOP.set()
        try:
            with mock.patch.object(turns, "prepare_agent"), \
                    mock.patch.object(turns, "herdr_json"), \
                    mock.patch.object(turns, "agent_status", return_value="working"):
                with self.assertRaises(turns.HubStopRequested):
                    turns.prompt_and_wait("herdr", "a", "x", timeout_ms=5000)
        finally:
            turns._HUB_STOP.clear()

    def test_prompt_and_wait_waits_for_busy_target_before_sending(self) -> None:
        # working, blocked, idle (wait), idle (re-check under lock), then the
        # post-submit polling sees working and idle.
        statuses = iter(["working", "blocked", "idle", "idle", "working", "idle"])
        calls: list[str] = []

        def fake_status(*_a, **_k):
            calls.append("status")
            return next(statuses)

        def fake_json(_herdr, args, **_k):
            calls.append("prompt" if args[:2] == ["agent", "prompt"] else "other")
            return {}

        with mock.patch.object(turns, "prepare_agent"), \
                mock.patch.object(turns, "herdr_json", side_effect=fake_json), \
                mock.patch.object(turns, "agent_status", side_effect=fake_status), \
                mock.patch.object(turns.time, "sleep"):
            turns.prompt_and_wait("herdr", "a", "x", timeout_ms=5000, poll_seconds=0)
        # Four status checks (three while waiting, one under the lock) come first.
        self.assertEqual(calls[:5], ["status"] * 4 + ["prompt"])

    def test_prompt_and_wait_does_not_send_when_status_is_unreadable(self) -> None:
        with mock.patch.object(turns, "prepare_agent") as prep, \
                mock.patch.object(turns, "herdr_json") as hj, \
                mock.patch.object(turns, "agent_status", side_effect=RuntimeError("no server")), \
                mock.patch.object(turns.time, "sleep"):
            with self.assertRaises(TimeoutError):
                turns.prompt_and_wait("herdr", "a", "x", timeout_ms=0, poll_seconds=0)
        hj.assert_not_called()
        prep.assert_not_called()

    def test_prompt_and_wait_rechecks_under_lock(self) -> None:
        # Idle while waiting, busy again at the locked re-check, then idle.
        statuses = iter(["idle", "working", "idle", "idle", "working", "idle"])
        sent: list[int] = []

        def fake_json(_herdr, args, **_k):
            if args[:2] == ["agent", "prompt"]:
                sent.append(1)
            return {}

        with mock.patch.object(turns, "prepare_agent"), \
                mock.patch.object(turns, "herdr_json", side_effect=fake_json), \
                mock.patch.object(turns, "agent_status", side_effect=lambda *a, **k: next(statuses)), \
                mock.patch.object(turns.time, "sleep"):
            turns.prompt_and_wait("herdr", "a", "x", timeout_ms=5000, poll_seconds=0)
        self.assertEqual(sent, [1])

    def test_prompt_and_wait_does_not_send_to_target_that_stays_busy(self) -> None:
        with mock.patch.object(turns, "prepare_agent") as prep, \
                mock.patch.object(turns, "herdr_json") as hj, \
                mock.patch.object(turns, "agent_status", return_value="working"), \
                mock.patch.object(turns.time, "sleep"):
            with self.assertRaises(TimeoutError):
                turns.prompt_and_wait("herdr", "a", "x", timeout_ms=0, poll_seconds=0)
        hj.assert_not_called()
        prep.assert_not_called()

    @staticmethod
    def _herdr_error(code=None, *, returncode=1, stderr=None):
        if stderr is None:
            stderr = json.dumps({"error": {"code": code, "message": "m"}})
        return turns.HerdrCommandError("x", returncode=returncode, stdout="", stderr=stderr)

    def _drive_prompt(self, statuses, responses, **kwargs):
        """Run prompt_and_wait; ``responses`` are raised (exceptions) or returned per prompt."""
        status_iter = iter(statuses)
        prompts: list[list[str]] = []
        replies = iter(responses)

        def fake_json(_herdr, args, **_k):
            if args[:2] == ["agent", "prompt"]:
                prompts.append(list(args))
                reply = next(replies, {})
                if isinstance(reply, BaseException):
                    raise reply
                return reply
            return {}

        last = statuses[-1]
        with mock.patch.object(turns, "prepare_agent"), \
                mock.patch.object(turns, "herdr_json", side_effect=fake_json), \
                mock.patch.object(turns, "agent_status", side_effect=lambda *a, **k: next(status_iter, last)), \
                mock.patch.object(turns.time, "sleep"):
            turns.prompt_and_wait("herdr", "a", "x", poll_seconds=0, **kwargs)
        return prompts

    def test_prompt_and_wait_sends_idle_target_with_require_idle(self) -> None:
        prompts = self._drive_prompt(["idle", "idle", "working", "idle"], [{}], timeout_ms=5000)
        self.assertEqual(prompts, [["agent", "prompt", "a", "x", "--require-idle"]])

    def test_prompt_and_wait_waits_out_a_server_refusal(self) -> None:
        prompts = self._drive_prompt(
            ["idle", "idle", "idle", "idle", "working", "idle"],
            [self._herdr_error("agent_not_idle"), {}],
            timeout_ms=5000,
        )
        self.assertEqual(len(prompts), 2)
        self.assertTrue(all(p[-1] == "--require-idle" for p in prompts))

    def test_prompt_and_wait_refused_until_busy_limit_is_busy_timeout(self) -> None:
        with self.assertRaises(turns.TargetBusyTimeout):
            self._drive_prompt(
                ["idle"], [self._herdr_error("agent_blocked")], timeout_ms=5000, busy_timeout_ms=0
            )

    def test_prompt_and_wait_without_require_idle_support(self) -> None:
        for error in (
            self._herdr_error("capability_unavailable"),
            self._herdr_error(returncode=2, stderr="error: unexpected argument '--require-idle' found"),
        ):
            with self.subTest(error=error.stderr):
                prompts = self._drive_prompt(["idle", "idle", "working", "idle"], [error, {}], timeout_ms=5000)
                self.assertEqual(
                    prompts,
                    [["agent", "prompt", "a", "x", "--require-idle"], ["agent", "prompt", "a", "x"]],
                )
                with self.assertRaises(turns.PromptNotSent):
                    self._drive_prompt(["idle"], [error, {}], timeout_ms=5000, strict_idle=True)

    def test_prompt_and_wait_other_errors_propagate(self) -> None:
        with self.assertRaises(turns.HerdrCommandError):
            self._drive_prompt(["idle"], [self._herdr_error("agent_prompt_failed")], timeout_ms=5000)

    def test_prompt_and_wait_refusal_then_busy_then_idle(self) -> None:
        prompts = self._drive_prompt(
            ["idle", "idle", "working", "working", "idle", "idle", "working", "idle"],
            [self._herdr_error("agent_not_idle"), {}],
            timeout_ms=5000,
        )
        self.assertEqual(prompts, [["agent", "prompt", "a", "x", "--require-idle"]] * 2)

    def test_prompt_and_wait_done_is_sent_with_flag(self) -> None:
        prompts = self._drive_prompt(["done", "done", "working", "done"], [{}], timeout_ms=5000)
        self.assertEqual(prompts, [["agent", "prompt", "a", "x", "--require-idle"]])

    def test_prompt_and_wait_fallback_rechecks_status_first(self) -> None:
        turns._REQUIRE_IDLE_FALLBACK_WARNED.clear()
        self.addCleanup(turns._REQUIRE_IDLE_FALLBACK_WARNED.clear)
        err = io.StringIO()
        with redirect_stderr(err):
            prompts = self._drive_prompt(
                # wait, lock → flagged (unsupported); wait idle, lock working → no send;
                # wait idle, lock idle → unflagged; then the post-submit polling.
                ["idle", "idle", "idle", "working", "idle", "idle", "working", "idle"],
                [self._herdr_error("capability_unavailable"), {}],
                timeout_ms=5000,
            )
        self.assertEqual(
            prompts,
            [["agent", "prompt", "a", "x", "--require-idle"], ["agent", "prompt", "a", "x"]],
        )
        self.assertIn("--require-idle", err.getvalue())

    def test_prompt_and_wait_unknown_right_after_refusal_is_not_sent(self) -> None:
        with self.assertRaises(turns.TargetBusyTimeout):
            self._drive_prompt(
                ["idle", "idle", "unknown"],
                [self._herdr_error("agent_not_idle"), {}],
                timeout_ms=5000,
                busy_timeout_ms=50,
            )

    def test_prompt_and_wait_strict_other_errors_propagate(self) -> None:
        with self.assertRaises(turns.HerdrCommandError):
            self._drive_prompt(
                ["idle"], [self._herdr_error("agent_prompt_failed")], timeout_ms=5000, strict_idle=True
            )

    def test_prompt_and_wait_unknown_status(self) -> None:
        prompts = self._drive_prompt(["unknown", "unknown", "working", "idle"], [{}], timeout_ms=5000)
        self.assertEqual(prompts, [["agent", "prompt", "a", "x"]])
        with mock.patch.object(turns, "herdr_json") as hj, \
                mock.patch.object(turns, "prepare_agent"), \
                mock.patch.object(turns, "agent_status", return_value="unknown"), \
                mock.patch.object(turns.time, "sleep"):
            with self.assertRaises(turns.TargetBusyTimeout):
                turns.prompt_and_wait("herdr", "a", "x", timeout_ms=5000, busy_timeout_ms=0,
                                      poll_seconds=0, strict_idle=True)
        hj.assert_not_called()

    def test_reader_snapshot_includes_uncommitted_and_untracked(self) -> None:
        import shutil as _shutil
        import subprocess as _sp

        if _shutil.which("git") is None:
            self.skipTest("git not available")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
            run = lambda *a: _sp.run(["git", "-C", str(repo), *a], check=True,
                                     capture_output=True, env=env)
            run("init", "-q")
            (repo / "tracked.txt").write_text("v1", encoding="utf-8")
            (repo / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
            run("add", ".")
            run("commit", "-q", "-m", "init")
            (repo / "tracked.txt").write_text("v2-uncommitted", encoding="utf-8")
            (repo / "new.txt").write_text("untracked", encoding="utf-8")
            (repo / "ignored.txt").write_text("secret-ish", encoding="utf-8")
            snap = turns.create_reader_snapshot(repo, "T1-S1-test")
            try:
                self.assertIsNotNone(snap)
                view = snap.workdir_view
                self.assertEqual((view / "tracked.txt").read_text(), "v2-uncommitted")
                self.assertEqual((view / "new.txt").read_text(), "untracked")
                self.assertFalse((view / "ignored.txt").exists())
                # Working tree and stash list untouched.
                self.assertEqual((repo / "tracked.txt").read_text(), "v2-uncommitted")
                stash = _sp.run(["git", "-C", str(repo), "stash", "list"],
                                capture_output=True, text=True).stdout
                self.assertEqual(stash.strip(), "")
            finally:
                turns.remove_reader_snapshot(snap)
            self.assertFalse(snap.worktree.exists())
            self.assertIsNone(turns.create_reader_snapshot(Path(tmp), "x"))


class PaneDialogTests(unittest.TestCase):
    def setUp(self) -> None:
        self._pane = os.environ.pop("HERDR_PANE_ID", None)

    def tearDown(self) -> None:
        if self._pane is not None:
            os.environ["HERDR_PANE_ID"] = self._pane

    def test_extract_argv(self) -> None:
        self.assertIsNone(turns.extract_turn_dialog_argv(["turn-run", "x"]))
        opts = turns.extract_turn_dialog_argv(
            ["turn-dialog", "--to=reviewer", "--rounds", "4", "--topic=-x, y", "--daemon"]
        )
        self.assertEqual(opts["to"], "reviewer")
        self.assertEqual(opts["rounds"], "4")
        self.assertEqual(opts["topic"], "-x, y")
        self.assertTrue(opts["daemon"])
        bare = turns.extract_turn_dialog_argv(["turn-dialog", "--to", "a", "hello", "there"])
        self.assertEqual(bare["topic"], "hello there")

    def _panes(self, panes, agents=()):
        def fake(herdr, args, env=None):
            if args[:2] == ["pane", "list"]:
                return {"result": {"panes": panes}}
            if args[:2] == ["agent", "list"]:
                return {"result": {"agents": list(agents)}}
            raise AssertionError(args)

        return mock.patch.object(turns, "herdr_json", side_effect=fake)

    def test_resolve_pane_by_name(self) -> None:
        panes = [
            {"pane_id": "w1:p1", "label": "boss"},
            {"pane_id": "w1:p2", "label": "dup"},
            {"pane_id": "w1:p3", "label": "dup"},
            {"pane_id": "w1:p4"},
        ]
        agents = [{"pane_id": "w1:p4", "name": "coder", "agent": "claude"}]
        with self._panes(panes, agents):
            self.assertEqual(turns.resolve_pane_by_name("h", "boss"), "w1:p1")
            self.assertEqual(turns.resolve_pane_by_name("h", "w1:p2"), "w1:p2")
            self.assertEqual(turns.resolve_pane_by_name("h", "coder"), "w1:p4")
            with self.assertRaisesRegex(RuntimeError, "2 panes"):
                turns.resolve_pane_by_name("h", "dup")
            with self.assertRaisesRegex(RuntimeError, "no pane named"):
                turns.resolve_pane_by_name("h", "ghost")

    def _drive(self, rounds, replies):
        """Run the dialog with agents that write *replies* in order."""
        calls = []
        replies = list(replies)

        def fake_prompt(herdr, pane, text, timeout_ms, env=None):
            calls.append((pane, text))
            marker = "ファイル "
            if "に保存してください" in text and marker in text and replies:
                path = text.split(marker, 1)[1].split(" ", 1)[0]
                Path(path).write_text(replies.pop(0), encoding="utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            with mock.patch.object(turns, "prompt_and_wait", side_effect=fake_prompt):
                code = turns.run_pane_dialog(
                    herdr="h",
                    source_pane="w1:p1",
                    target_pane="w1:p2",
                    source_name="boss",
                    target_name="reviewer",
                    topic="design",
                    rounds=rounds,
                    run_dir=run_dir,
                    timeout_ms=1000,
                )
            transcript = (run_dir / "transcript.md").read_text(encoding="utf-8")
        return code, calls, transcript

    def test_two_rounds_alternate_and_finish_on_source(self) -> None:
        code, calls, transcript = self._drive(2, ["A1", "B1", "A2", "B2"])
        self.assertEqual(code, 0)
        self.assertEqual(
            [pane for pane, _ in calls], ["w1:p1", "w1:p2", "w1:p1", "w1:p2", "w1:p1"]
        )
        self.assertIn("A1", calls[1][1])
        self.assertIn("B2", calls[4][1])
        self.assertIn("返信は不要", calls[4][1])
        for text in ("A1", "B1", "A2", "B2"):
            self.assertIn(text, transcript)

    def test_end_marker_stops_early(self) -> None:
        code, calls, _ = self._drive(5, ["A1", "[END] done"])
        self.assertEqual(code, 0)
        self.assertEqual([pane for pane, _ in calls], ["w1:p1", "w1:p2", "w1:p1"])
        self.assertIn("返信は不要", calls[2][1])

    def test_missing_reply_file_fails_after_one_reminder(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "reviewer did not write"):
            self._drive(1, ["A1"])

    def test_run_turn_dialog_rejects_self_and_non_agent(self) -> None:
        os.environ["HERDR_PANE_ID"] = "w1:p1"
        panes = [{"pane_id": "w1:p1", "label": "boss"}, {"pane_id": "w1:p2", "label": "sh"}]
        agents = [{"pane_id": "w1:p1", "agent": "claude"}]
        base = {"rounds": "2", "topic": "t", "timeout_min": "1", "dry_run": True}
        with self._panes(panes, agents), mock.patch.object(turns, "notify_herdr") as note:
            self.assertEqual(turns.run_turn_dialog(herdr="h", opts={**base, "to": "boss"}), 2)
            self.assertEqual(turns.run_turn_dialog(herdr="h", opts={**base, "to": "sh"}), 2)
            self.assertEqual(
                turns.run_turn_dialog(herdr="h", opts={**base, "to": "boss", "rounds": "21"}), 2
            )
            self.assertEqual(note.call_count, 3)
        agents.append({"pane_id": "w1:p2", "agent": "codex"})
        with self._panes(panes, agents), mock.patch.object(turns, "notify_herdr"):
            self.assertEqual(turns.run_turn_dialog(herdr="h", opts={**base, "to": "sh"}), 0)


class TurnForumStatusTests(unittest.TestCase):
    """turn-forum status: forum.json と登録だけを読み、本文と役割は出さない。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.object(turns.tempfile, "gettempdir", return_value=self._tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.run_dir = Path(self._tmp.name) / "run"
        self.run_dir.mkdir()

    def _write(self, **overrides) -> None:
        data = {
            "schema": 1,
            "topic": "# 議題：秘密の題\n本文",
            "started": "2026-12-21T00:00:00.000+00:00",
            "finished": None,
            "phase": "discussion",
            "outcome": None,
            "moderator": "w1:p9",
            "limits": {"total_posts": 40},
            "posts": 5,
            "board": 6,
            "members": [
                {"name": "a", "pane": "w1:p1", "label": "pane-1", "role": "役割の本文", "state": "active",
                 "stalls": 0, "wakes": 2, "max_wakes": 12, "posts": 3, "max_posts": 10, "closed": False},
                {"name": "b", "pane": "w1:p2", "label": "pane-2", "role": "役割の本文", "state": "active",
                 "stalls": 1, "wakes": 1, "max_wakes": 6, "posts": 2, "max_posts": 3, "closed": True},
            ],
            "rejections": 0,
        }
        data.update(overrides)
        (self.run_dir / "forum.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def _register(self, pane: str, run_dir: Path, pid: int = 4242) -> None:
        path = turns._runner_registry_path("forums", pane)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"pid": pid, "run_dir": str(run_dir), "panes": [pane]}), encoding="utf-8")

    def _main(self, argv, env_pane=None):
        out, err = io.StringIO(), io.StringIO()
        env = {"HERDR_PANE_ID": env_pane} if env_pane else {}
        with mock.patch.dict(os.environ, env, clear=False), redirect_stdout(out), redirect_stderr(err):
            if not env_pane:
                os.environ.pop("HERDR_PANE_ID", None)
            code = turns.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_finished_record(self) -> None:
        self._write(finished="2026-12-21T00:05:00.000+00:00", outcome="all-closed", phase="closing")
        summary = turns.forum_status_summary(self.run_dir)
        self.assertEqual(summary["status"], turns.FORUM_STATUS_FINISHED)
        self.assertEqual(summary["outcome"], "all-closed")
        self.assertIsNone(summary["runner_pid"])

    def test_unfinished_without_runner_is_not_called_running(self) -> None:
        self._write()
        summary = turns.forum_status_summary(self.run_dir)
        self.assertEqual(summary["status"], turns.FORUM_STATUS_UNFINISHED_NO_RUNNER)
        self.assertIsNone(summary["seconds_since_saved"])
        text = turns.format_forum_status(summary)
        self.assertIn("saved_at が無い", text)
        self._write(outcome="running")
        self.assertNotIn("終了理由", turns.format_forum_status(turns.forum_status_summary(self.run_dir)))
        self.assertNotIn("稼働中です", text)

    def test_unfinished_with_live_runner_for_this_run_dir(self) -> None:
        self._write()
        self._register("w1:p9", self.run_dir)
        with mock.patch.object(turns, "_pid_runs_turns_runner", return_value=True):
            summary = turns.forum_status_summary(self.run_dir)
        self.assertEqual(summary["status"], turns.FORUM_STATUS_UNFINISHED_RUNNER_SEEN)
        self.assertEqual(summary["runner_pid"], 4242)
        self.assertIn("未確認", summary["status_title"])

    def test_runner_of_another_forum_or_dead_pid_is_ignored(self) -> None:
        self._write()
        other = Path(self._tmp.name) / "other"
        other.mkdir()
        self._register("w1:p1", other)
        with mock.patch.object(turns, "_pid_runs_turns_runner", return_value=True):
            self.assertEqual(
                turns.forum_status_summary(self.run_dir)["status"], turns.FORUM_STATUS_UNFINISHED_NO_RUNNER
            )
        self._register("w1:p1", self.run_dir)
        with mock.patch.object(turns, "_pid_runs_turns_runner", return_value=False):
            self.assertEqual(
                turns.forum_status_summary(self.run_dir)["status"], turns.FORUM_STATUS_UNFINISHED_NO_RUNNER
            )
        # status は読むだけで、登録を消さない
        self.assertTrue(turns._runner_registry_path("forums", "w1:p1").exists())

    def test_saved_at_age(self) -> None:
        self._write(saved_at="2026-12-21T00:00:10.000+00:00")
        now = datetime.fromisoformat("2026-12-21T00:01:10.000+00:00")
        summary = turns.forum_status_summary(self.run_dir, now=now)
        self.assertEqual(summary["seconds_since_saved"], 60.0)
        self.assertIn("進んだ時刻ではない", turns.format_forum_status(summary))

    def test_output_has_no_role_or_topic_body(self) -> None:
        self._write()
        code, out, _err = self._main(["turn-forum", "status", "--run-dir", str(self.run_dir)])
        self.assertEqual(code, 0)
        self.assertNotIn("役割の本文", out)
        self.assertNotIn("秘密の題", out)
        code, out, _err = self._main(["turn-forum", "status", "--run-dir", str(self.run_dir), "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertNotIn("役割の本文", out)
        self.assertNotIn("秘密の題", out)
        self.assertEqual([m["name"] for m in payload["members"]], ["a", "b"])

    def test_missing_or_broken_record(self) -> None:
        code, _out, err = self._main(["turn-forum", "status", "--run-dir", str(self.run_dir)])
        self.assertEqual(code, 1)
        self.assertIn("forum.json", err)
        (self.run_dir / "forum.json").write_text("{broken", encoding="utf-8")
        code, _out, err = self._main(["turn-forum", "status", "--run-dir", str(self.run_dir)])
        self.assertEqual(code, 1)

    def test_default_run_dir_comes_from_this_pane(self) -> None:
        self._write()
        self._register("w1:p9", self.run_dir)
        code, out, _err = self._main(["turn-forum", "status"], env_pane="w1:p9")
        self.assertEqual(code, 0)
        self.assertIn(str(self.run_dir), out)
        code, _out, err = self._main(["turn-forum", "status"], env_pane="w1:p5")
        self.assertEqual(code, 1)
        code, _out, _err = self._main(["turn-forum", "status"])
        self.assertEqual(code, 2)

    def test_odd_shapes_do_not_crash(self) -> None:
        (self.run_dir / "forum.json").write_text("[]", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            turns.forum_status_summary(self.run_dir)
        code, _out, _err = self._main(["turn-forum", "status", "--run-dir", str(self.run_dir)])
        self.assertEqual(code, 1)
        self._write(members="x", limits=None)
        summary = turns.forum_status_summary(self.run_dir)
        self.assertEqual(summary["members"], [])
        self.assertIsNone(summary["total_posts"])
        self._write(members=[1, "a", {"name": "z"}])
        summary = turns.forum_status_summary(self.run_dir)
        self.assertEqual([m["name"] for m in summary["members"]], ["z"])
        self.assertIn("不明", turns.format_forum_status(summary))

    def test_saved_at_odd_values(self) -> None:
        now = datetime.fromisoformat("2026-12-21T00:01:00.000+00:00")
        for value in ("2026-12-21T00:00:00", "broken", 5):
            with self.subTest(value=value):
                self._write(saved_at=value)
                summary = turns.forum_status_summary(self.run_dir, now=now)
                self.assertIsNone(summary["seconds_since_saved"])
        self._write(saved_at="2026-12-21T00:05:00.000+00:00")
        self.assertEqual(turns.forum_status_summary(self.run_dir, now=now)["seconds_since_saved"], 0.0)

    def test_status_help_and_bad_arguments(self) -> None:
        code, _out, _err = self._main(["turn-forum", "status", "-h"])
        self.assertEqual(code, 0)
        code, _out, _err = self._main(["turn-forum", "status", "--bogus"])
        self.assertEqual(code, 2)

    def test_forum_json_records_saved_at(self) -> None:
        members = []
        for index, name in enumerate(("a", "b"), 1):
            member = turns.ForumMember(name=name, pane_ref=f"pane-{index}", role="r")
            member.pane = f"w1:p{index}"
            member.label = f"pane-{index}"
            members.append(member)
        (self.run_dir / "f").mkdir()
        run = turns.ForumRun(herdr="h", members=members, topic="議題", run_dir=self.run_dir / "f")
        run.save()
        data = json.loads((self.run_dir / "f" / "forum.json").read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], 1)
        self.assertIsNotNone(turns._forum_status_age_seconds(data["saved_at"]))


if __name__ == "__main__":
    unittest.main()


class ReviewFixRegressionTests(unittest.TestCase):

    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, {"HERDR_PANE_ID": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
    def test_status_with_trailing_prose_is_honored(self) -> None:
        for text, want in [
            ("STATUS: DONE — goal met", "DONE"),
            ("**STATUS:** DONE.", "DONE"),
            ("STATUS: ESCALATE (need owner)", "ESCALATE"),
        ]:
            directive = turns.parse_leader_directive(text, known_agents=["agent-a"])
            self.assertEqual(directive.status, want, text)
        template = turns.parse_leader_directive(
            "STATUS: CONTINUE | DONE | STOP", known_agents=["agent-a"]
        )
        self.assertEqual(template.status, "CONTINUE")

    def test_code_review_role_is_read(self) -> None:
        self.assertEqual(turns.resolve_hub_assignment_mode("code review"), "read")
        spec = turns.lookup_hub_role("レビュー (QA.REVIEW)")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.key, "qa.review")

    def test_auto_yes_danger_patterns(self) -> None:
        for text in [
            "rm -r -f x", "rm --recursive --force x", "git push origin +main",
            "git push --delete origin b", "DELETE FROM users", "git restore .",
            "git branch -D x",
        ]:
            self.assertIsNotNone(turns.auto_yes_dangerous_match(text), text)
        for text in ["git branch -d merged", "sudo\nfoo", "git push origin main\n-f"]:
            self.assertIsNone(turns.auto_yes_dangerous_match(text), text)

    def test_agent_read_text_keeps_bottom_of_screen(self) -> None:
        screen = "\n".join(f"line {i}" for i in range(2000)) + "\nSTATUS: DONE"
        completed = mock.Mock(returncode=0, stdout=screen, stderr="")
        with mock.patch.object(turns.subprocess, "run", return_value=completed):
            text = turns.agent_read_text("herdr", "boss", max_chars=500)
        self.assertTrue(text.rstrip().endswith("STATUS: DONE"))

    def test_stop_handler_only_sets_flag(self) -> None:
        previous = turns.install_hub_stop_handler()
        try:
            handler = turns.signal.getsignal(turns.signal.SIGTERM)
            handler(turns.signal.SIGTERM, None)  # must not raise
            self.assertTrue(turns._HUB_STOP.is_set())
        finally:
            turns._HUB_STOP.clear()
            turns.restore_hub_stop_handler(previous)

    def test_pid_check_ignores_unrelated_command_lines(self) -> None:
        with mock.patch.object(turns, "_pid_is_running", return_value=True):
            with mock.patch.object(
                turns, "_pid_command_args",
                return_value=["less", "herdr-turns-notes/TURN1.md"],
            ):
                self.assertFalse(turns._pid_runs_turns_runner(42))
            with mock.patch.object(
                turns, "_pid_command_args",
                return_value=["/usr/bin/python3", "/x/herdr_agent_turns.py", "--daemon"],
            ):
                self.assertTrue(turns._pid_runs_turns_runner(42))
            with mock.patch.object(turns, "_pid_command_args", return_value=None):
                self.assertFalse(turns._pid_runs_turns_runner(42))

    def test_write_hub_pid_refuses_second_live_hub(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            (notes / turns.HUB_PID_NAME).write_text('{"pid": 999999}', encoding="utf-8")
            with mock.patch.object(turns, "_pid_runs_turns_runner", return_value=True):
                with self.assertRaises(RuntimeError):
                    turns.write_hub_pid(notes, leader="boss")
            with mock.patch.object(turns, "_pid_runs_turns_runner", return_value=False):
                turns.write_hub_pid(notes, leader="boss")

    def test_turn_stop_finds_hub_via_pane_registry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            turns.tempfile, "gettempdir", return_value=tmp
        ), mock.patch.object(turns, "notify_herdr"):
            hub_notes = Path(tmp) / "repo" / "hub-notes"
            hub_notes.mkdir(parents=True)
            with mock.patch.dict(os.environ, {"HERDR_PANE_ID": "w1:p1"}):
                turns.write_hub_pid(hub_notes, leader="boss")
                elsewhere = Path(tmp) / "repo" / "sub" / "hub-notes"
                with mock.patch.object(turns, "_pid_runs_turns_runner", return_value=True), \
                        mock.patch.object(turns.os, "kill") as kill:
                    self.assertEqual(
                        turns.run_turn_stop(herdr="herdr", notes_dir=elsewhere), 0
                    )
                kill.assert_called_once_with(os.getpid(), turns.signal.SIGTERM)
                turns.clear_hub_pid(hub_notes)
                self.assertFalse(turns.hub_registry_path("w1:p1").exists())


class PaneDialogStopTests(unittest.TestCase):
    def setUp(self) -> None:
        self._pane = os.environ.pop("HERDR_PANE_ID", None)
        self._tmp = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(
            turns.tempfile, "gettempdir", return_value=self._tmp.name
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def tearDown(self) -> None:
        os.environ.pop("HERDR_PANE_ID", None)
        if self._pane is not None:
            os.environ["HERDR_PANE_ID"] = self._pane

    def _alive(self, *pids):
        alive = set(pids)
        return mock.patch.object(
            turns, "_pid_runs_turns_runner", side_effect=lambda pid: pid in alive
        )

    def test_register_live_stale_and_unregister(self) -> None:
        record = {"pid": 4242, "panes": ["w1:p1", "w1:p2"]}
        turns.register_dialog(["w1:p1", "w1:p2"], record)
        with self._alive(4242):
            self.assertEqual(turns.live_dialog_record("w1:p2")["pid"], 4242)
        with self._alive():
            self.assertIsNone(turns.live_dialog_record("w1:p1"))
        self.assertFalse(turns.dialog_registry_path("w1:p1").exists())
        # Only the owner pid removes records.
        turns.unregister_dialog(["w1:p2"], pid=1)
        self.assertTrue(turns.dialog_registry_path("w1:p2").exists())
        turns.unregister_dialog(["w1:p2"], pid=4242)
        self.assertFalse(turns.dialog_registry_path("w1:p2").exists())

    def test_register_is_all_or_nothing(self) -> None:
        real_write = Path.write_text
        calls = {"n": 0}

        def flaky(path, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("disk full")
            return real_write(path, *args, **kwargs)

        with mock.patch.object(Path, "write_text", flaky):
            with self.assertRaisesRegex(RuntimeError, "could not record"):
                turns.register_dialog(["w1:p1", "w1:p2"], {"pid": 1})
        self.assertFalse(turns.dialog_registry_path("w1:p1").exists())
        self.assertFalse(turns.dialog_registry_path("w1:p2").exists())

    def test_panes_busy_in_dialog_or_hub_are_refused(self) -> None:
        turns.register_dialog(["w1:p2", "w1:p9"], {"pid": 77})
        with self._alive(77):
            with self.assertRaisesRegex(RuntimeError, "reviewer is already in a dialog"):
                turns.check_dialog_panes_free([("w1:p1", "boss"), ("w1:p2", "reviewer")])
        hub = turns.hub_registry_path("w1:p1")
        hub.parent.mkdir(parents=True, exist_ok=True)
        hub.write_text(json.dumps({"pid": 88, "notes_dir": "/x"}), encoding="utf-8")
        with self._alive(88):
            with self.assertRaisesRegex(RuntimeError, "leader hub"):
                turns.check_dialog_panes_free([("w1:p1", "boss")])

    def test_hub_refuses_to_start_in_a_dialog_pane(self) -> None:
        os.environ["HERDR_PANE_ID"] = "w1:p1"
        turns.register_dialog(["w1:p1"], {"pid": 99})
        with self._alive(99), tempfile.TemporaryDirectory() as notes:
            with self.assertRaisesRegex(RuntimeError, "pane-to-pane dialog"):
                turns.write_hub_pid(Path(notes), leader="boss")

    def _run_dialog(self, outcome):
        os.environ["HERDR_PANE_ID"] = "w1:p1"
        panes = [{"pane_id": "w1:p1", "label": "boss"}, {"pane_id": "w1:p2", "label": "rev"}]
        agents = [{"pane_id": "w1:p1", "agent": "claude"}, {"pane_id": "w1:p2", "agent": "codex"}]

        def fake_json(herdr, args, env=None):
            if args[:2] == ["pane", "list"]:
                return {"result": {"panes": panes}}
            return {"result": {"agents": agents}}

        seen_records = []

        def fake_run(**kwargs):
            kwargs["on_round"](0)
            kwargs["on_round"](2)
            seen_records.append(turns._read_dialog_record("w1:p2"))
            if isinstance(outcome, BaseException):
                raise outcome
            return 0

        with tempfile.TemporaryDirectory() as run_dir, \
                mock.patch.object(turns, "herdr_json", side_effect=fake_json), \
                mock.patch.object(turns, "herdr_run") as herdr_run, \
                mock.patch.object(turns, "run_pane_dialog", side_effect=fake_run), \
                mock.patch.object(turns, "notify_herdr") as note:
            code = turns.run_turn_dialog(
                herdr="h",
                opts={"to": "rev", "rounds": "3", "topic": "t", "timeout_min": "1",
                      "run_dir": Path(run_dir)},
            )
        metadata = [c.args[1] for c in herdr_run.call_args_list]
        return code, metadata, seen_records, [c.args[1] for c in note.call_args_list]

    def test_dialog_reports_progress_and_always_cleans_up(self) -> None:
        for outcome, expected in (
            (None, 0),
            (turns.HubStopRequested("stop"), 1),
            (RuntimeError("boom"), 1),
        ):
            with self.subTest(outcome=outcome):
                code, metadata, seen, titles = self._run_dialog(outcome)
                self.assertEqual(code, expected)
                self.assertEqual(seen[0]["panes"], ["w1:p1", "w1:p2"])
                progress = [m for m in metadata if "--token" in m]
                self.assertIn("herdr_dialog=2/3 ⇄ rev", progress[-2])
                self.assertIn("herdr_dialog=2/3 ⇄ boss", progress[-1])
                cleared = [m[2] for m in metadata if "--clear-token" in m]
                self.assertEqual(sorted(cleared), ["w1:p1", "w1:p2"])
                self.assertFalse(turns.dialog_registry_path("w1:p1").exists())
                self.assertFalse(turns.dialog_registry_path("w1:p2").exists())
                if isinstance(outcome, turns.HubStopRequested):
                    self.assertIn("2/3 往復で終了", titles[-1])

    def test_stop_signals_live_dialog_from_either_pane(self) -> None:
        turns.register_dialog(
            ["w1:p1", "w1:p2"], {"pid": 4242, "panes": ["w1:p1", "w1:p2"], "timeout_min": 7}
        )
        os.environ["HERDR_PANE_ID"] = "w1:p2"
        with self._alive(4242), mock.patch.object(turns.os, "kill") as kill, \
                mock.patch.object(turns, "notify_herdr") as note:
            self.assertEqual(turns.run_turn_dialog_stop(herdr="h"), 0)
        kill.assert_called_once_with(4242, turns.signal.SIGTERM)
        self.assertIn("最大 7 分", note.call_args.args[2])

    def test_stop_on_stale_dialog_clears_records_and_display(self) -> None:
        turns.register_dialog(["w1:p1", "w1:p2"], {"pid": 4242, "panes": ["w1:p1", "w1:p2"]})
        os.environ["HERDR_PANE_ID"] = "w1:p1"
        with self._alive(), mock.patch.object(turns.os, "kill") as kill, \
                mock.patch.object(turns, "herdr_run") as herdr_run, \
                mock.patch.object(turns, "notify_herdr"):
            self.assertEqual(turns.run_turn_dialog_stop(herdr="h"), 1)
        kill.assert_not_called()
        self.assertFalse(turns.dialog_registry_path("w1:p2").exists())
        cleared = sorted(c.args[1][2] for c in herdr_run.call_args_list)
        self.assertEqual(cleared, ["w1:p1", "w1:p2"])


class TeamStage0Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._pane = os.environ.pop("HERDR_PANE_ID", None)
        self._tmp = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(turns.tempfile, "gettempdir", return_value=self._tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        turns._TEAM_STOP.clear()
        self.addCleanup(turns._TEAM_STOP.clear)

    def tearDown(self) -> None:
        os.environ.pop("HERDR_PANE_ID", None)
        if self._pane is not None:
            os.environ["HERDR_PANE_ID"] = self._pane

    # -- definition ---------------------------------------------------------
    def test_build_team_validates_and_orders_leader_first(self) -> None:
        members = turns.build_team(
            [
                {"pane": "pane-2", "role": "impl"},
                {"pane": "pane-1", "role": "leader"},
                {"pane": "pane-3", "role": "qa", "mode": "read", "title": "検証"},
            ]
        )
        self.assertEqual([m.role for m in members], ["leader", "impl", "qa"])
        self.assertEqual(members[1].mode, "write")  # unknown role → safe default
        self.assertEqual(members[2].mode, "read")
        self.assertEqual(members[2].title, "検証")
        presets = turns.build_team(
            [
                {"pane": "p1", "role": "leader"},
                {"pane": "p2", "role": "impl"},
                {"pane": "p3", "role": "review", "mode": "read"},
                {"pane": "p4", "role": "legal"},
            ]
        )
        self.assertEqual(
            [m.title for m in presets], ["リーダー", "実装", "レビュー", "legal"]
        )
        self.assertIn("- 実装（role: impl、", turns.team_roster_text(presets))
        five = turns.build_team(
            [{"pane": f"p{i}", "role": r} for i, r in enumerate(
                ["leader", "impl", "review", "test", "research"]
            )]
        )
        self.assertEqual(len(five), 5)
        eight = turns.build_team(
            [{"pane": f"p{i}", "role": ("leader" if i == 0 else f"m{i}")} for i in range(8)]
        )
        self.assertEqual([m.role for m in eight][0], "leader")
        self.assertEqual(len(eight), 8)
        bad = [
            ([{"pane": "a", "role": "leader"}], "at least 2 panes"),
            ([{"pane": "a", "role": "impl"}, {"pane": "b", "role": "qa"}], "exactly one"),
            ([{"pane": "a", "role": "leader"}, {"pane": "a", "role": "qa"}], "used twice"),
            ([{"pane": "a", "role": "leader"}, {"pane": "b", "role": "Bad"}], "must match"),
            ([{"pane": "a", "role": "leader"}, {"pane": "b", "role": "qa", "mode": "x"}], "read or write"),
        ]
        for raw, message in bad:
            with self.subTest(message=message):
                with self.assertRaisesRegex(RuntimeError, message):
                    turns.build_team(raw)

    def test_build_team_expands_repeated_auto_roles(self) -> None:
        members = turns.build_team(
            [
                {"pane": "p1", "role": "leader"},
                {"pane": "p2", "role": "auto", "mode": "write"},
                {"pane": "p3", "role": "auto-2"},
                {"pane": "p4", "role": "auto"},
            ]
        )
        self.assertEqual(
            [m.role for m in members], ["leader", "auto", "auto-2", "auto-3"]
        )
        self.assertEqual(members[1].title, "おまかせ")
        self.assertEqual(members[3].title, "おまかせ3")
        self.assertEqual(members[1].mode, "write")
        self.assertEqual(members[3].mode, "write")
        self.assertEqual(members[1].instructions, turns.TEAM_AUTO_INSTRUCTIONS)

    def test_team_file_and_argv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "team.toml"
            path.write_text(
                'goal = "ship"\nsteps = 3\n'
                '[[member]]\npane = "pane-1"\nrole = "leader"\n'
                '[[member]]\npane = "pane-2"\nrole = "impl"\ninstructions = "実装"\n',
                encoding="utf-8",
            )
            settings, raw = turns.load_team_file(path)
        self.assertEqual(settings, {"goal": "ship", "steps": 3})
        self.assertEqual(raw[1]["instructions"], "実装")
        opts = turns.extract_turn_team_argv(
            ["turn-team", "start", "--leader", "boss", "--member=pane-3=qa:read", "--goal=-x", "--daemon"]
        )
        self.assertEqual(opts["action"], "start")
        self.assertEqual(opts["members"], ["pane-3=qa:read"])
        self.assertEqual(opts["goal"], "-x")
        self.assertEqual(turns.extract_turn_team_argv(["turn-team", "stop"])["action"], "stop")
        self.assertEqual(
            turns.parse_team_member_spec("pane-3=qa:read"),
            {"pane": "pane-3", "role": "qa", "mode": "read"},
        )
        with self.assertRaises(RuntimeError):
            turns.parse_team_member_spec("pane-3")

    # -- brief files -------------------------------------------------------
    def _brief(self, name="brief.md", token="Tok3nAbc12", body="# 役割\n使命: 点検する\n"):
        path = Path(self._tmp.name) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{body}\nBRIEF_TOKEN: {token}\n" if token else body, encoding="utf-8")
        return path

    def test_team_file_resolves_brief_file_relative_to_the_team_file(self) -> None:
        brief = self._brief("teams/briefs/impl.md")
        team = Path(self._tmp.name) / "teams" / "team.toml"
        team.write_text(
            '[[member]]\npane = "pane-1"\nrole = "leader"\n'
            '[[member]]\npane = "pane-2"\nrole = "impl"\nbrief_file = "briefs/impl.md"\n'
            '[[member]]\npane = "pane-3"\nrole = "qa"\nmode = "read"\n',
            encoding="utf-8",
        )
        other = Path(self._tmp.name) / "elsewhere"
        other.mkdir()
        cwd = os.getcwd()
        try:
            os.chdir(other)
            _, raw = turns.load_team_file(team)
        finally:
            os.chdir(cwd)
        self.assertEqual(raw[1]["brief_file"], str(brief.resolve()))
        self.assertNotIn("brief_file", raw[2])
        members = turns.build_team(raw)
        self.assertEqual(members[1].brief_file, str(brief.resolve()))
        self.assertEqual(members[2].brief_file, "")

    def test_build_team_rejects_unusable_brief_files(self) -> None:
        cases = {
            "missing": str(Path(self._tmp.name) / "nope.md"),
            "no token": str(self._brief("none.md", token=None)),
            "short token": str(self._brief("short.md", token="abc")),
            "two tokens": str(self._brief("two.md", body="BRIEF_TOKEN: Other12345\n")),
            "fenced only": str(self._brief(
                "fenced.md", token=None, body="```\nBRIEF_TOKEN: Tok3nAbc12\n```\n",
            )),
            "relative": "brief.md",
        }
        for label, brief in cases.items():
            with self.subTest(label), self.assertRaises(RuntimeError):
                turns.build_team([
                    {"pane": "p1", "role": "leader"},
                    {"pane": "p2", "role": "impl", "brief_file": brief},
                ])
        big = Path(self._tmp.name) / "big.md"
        big.write_text("BRIEF_TOKEN: Tok3nAbc12\n" + "x" * turns.TEAM_BRIEF_MAX_BYTES, encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "larger than"):
            turns.build_team([
                {"pane": "p1", "role": "leader"},
                {"pane": "p2", "role": "impl", "brief_file": str(big)},
            ])
        leader = turns.build_team([
            {"pane": "p1", "role": "leader", "brief_file": str(self._brief())},
            {"pane": "p2", "role": "impl"},
        ])[0]
        self.assertEqual(leader.brief_file, str(self._brief()))
        self.assertEqual(turns.read_team_brief_token(str(self._brief())), "Tok3nAbc12")

    def test_team_task_prompt_points_to_brief_without_embedding_it(self) -> None:
        brief = self._brief(body="# 役割\nSECRET-BRIEF-BODY\n")
        members = turns.build_team([
            {"pane": "p1", "role": "leader"},
            {"pane": "p2", "role": "impl", "brief_file": str(brief)},
            {"pane": "p3", "role": "qa", "mode": "read"},
        ])
        task = turns.TeamTask(id="t1", role="impl", instructions="直す", step=1, nonce="n1")
        prompt = turns.team_task_prompt(
            member=members[1], task=task, goal="g", reply_path=Path("/r/reply.md"), workdir_note="",
        )
        self.assertIn(str(brief), prompt)
        self.assertIn("BRIEF_ACK:", prompt)
        self.assertNotIn("SECRET-BRIEF-BODY", prompt)
        self.assertNotIn("Tok3nAbc12", prompt)
        plain = turns.team_task_prompt(
            member=members[2], task=task, goal="g", reply_path=Path("/r/reply.md"), workdir_note="",
        )
        self.assertNotIn("BRIEF_ACK", plain)

    def test_parse_team_brief_ack_ignores_fenced_and_inline_values(self) -> None:
        self.assertEqual(turns.parse_team_brief_ack("BRIEF_ACK: abc123XYZ"), {"abc123XYZ"})
        self.assertEqual(turns.parse_team_brief_ack("  brief_ack：abc123XYZ  "), {"abc123XYZ"})
        self.assertEqual(turns.parse_team_brief_ack("```\nBRIEF_ACK: x\n```\nok"), set())
        self.assertEqual(turns.parse_team_brief_ack("see BRIEF_ACK: x here"), set())

    def _brief_run(self, replies, *, steps=3, plans=None, **kwargs):
        """*replies* entries: text after the nonce, an exception, or RAW:<whole reply>."""
        brief = self._brief()
        calls = []

        def reply(role, nonce, prompt):
            if role != "impl":
                return f"{nonce}\nok\nREPLY_END\n"
            calls.append(prompt)
            item = replies[len(calls) - 1]
            if isinstance(item, BaseException):
                raise item
            if item.startswith("RAW:"):
                return item[4:]
            return f"{nonce}\n{item}\nREPLY_END\n"

        result = self._run(
            plans or [self._plan("CONTINUE", [{"id": "t1", "to": "impl", "instructions": "直す"}]),
                      self._plan("DONE")],
            reply, briefs={"impl": brief}, steps=steps, **kwargs,
        )
        return result, calls

    def test_brief_ack_reask_with_broken_reply_keeps_the_first_reply_and_warns(self) -> None:
        (outcome, run, saved, status_md, *_), calls = self._brief_run(
            ["最初の結果", "RAW:nonce を書き忘れた\n"]
        )
        self.assertEqual(outcome, "done")
        self.assertEqual(len(calls), 2)
        task = saved["tasks"][0]
        self.assertEqual(task["state"], "done")
        self.assertEqual(task["result"], "最初の結果")
        self.assertIn("BRIEF_ACK", task["warning"])

    def test_brief_ack_reask_timeout_keeps_the_first_reply_and_warns(self) -> None:
        with mock.patch.object(turns, "interrupt_agent_if_busy") as interrupt:
            (outcome, run, saved, status_md, *_), calls = self._brief_run(
                ["最初の結果", TimeoutError("timed out")]
            )
        self.assertEqual(outcome, "done")
        task = saved["tasks"][0]
        self.assertEqual(task["state"], "done")
        self.assertEqual(task["result"], "最初の結果")
        self.assertIn("BRIEF_ACK", task["warning"])
        log = (run.run_dir / "team.log").read_text(encoding="utf-8")
        self.assertIn("event=brief-ack-reask-failed", log)
        self.assertIn("event=brief-ack-mismatch", log)

    def test_resume_rechecks_brief_files(self) -> None:
        (outcome, run, *_), _ = self._brief_run(
            ["BRIEF_ACK: Tok3nAbc12"], steps=1,
            plans=[self._plan("CONTINUE", [{"id": "t1", "to": "impl", "instructions": "直す"}])],
        )
        self.assertEqual(outcome, "step-limit")
        resumed = turns.TeamRun.from_saved(
            herdr="h", run_dir=run.run_dir, extra_steps=1, owner_reply=None,
        )
        self.assertEqual(resumed.workers["impl"].brief_file, str(self._brief()))
        self._brief(token=None)
        with self.assertRaisesRegex(RuntimeError, "BRIEF_TOKEN"):
            turns.TeamRun.from_saved(herdr="h", run_dir=run.run_dir, extra_steps=1, owner_reply=None)
        Path(self._brief()).unlink()
        with self.assertRaisesRegex(RuntimeError, "does not exist"):
            turns.TeamRun.from_saved(herdr="h", run_dir=run.run_dir, extra_steps=1, owner_reply=None)

    def _leader_plan(self, status, ack=None, tasks=()):
        def make(step, nonce):
            plan = self._plan(status, tasks)(step, nonce)
            if ack is not None:
                plan["brief_ack"] = ack
            return plan
        return make

    def test_leader_prompt_points_to_brief_and_asks_for_brief_ack(self) -> None:
        brief = self._brief("leader.md", body="# 進行役\nLEADER-BODY\n")
        outcome, run, saved, status_md, prompts, *_ = self._run(
            [self._leader_plan("DONE", "Tok3nAbc12")], lambda *a: None, leader_brief=brief,
        )
        self.assertEqual(outcome, "done")
        leader_prompts = [t for p, t in prompts if p == "p1"]
        self.assertEqual(len(leader_prompts), 1)
        self.assertIn(str(brief), leader_prompts[0])
        self.assertIn('"brief_ack"', leader_prompts[0])
        self.assertNotIn("LEADER-BODY", leader_prompts[0])
        self.assertNotIn("Tok3nAbc12", leader_prompts[0])
        self.assertNotIn("warning", saved["plans"][0])
        plain = turns.team_leader_prompt(
            goal="g", members=run.members, step=1, steps=1, plan_path=Path("/p/plan.json"),
            nonce="n", results_text="",
        )
        self.assertNotIn("brief_ack", plain)

    def test_leader_brief_ack_is_reasked_once(self) -> None:
        brief = self._brief("leader.md")
        outcome, run, saved, status_md, prompts, *_ = self._run(
            [self._leader_plan("DONE"), self._leader_plan("DONE", "Tok3nAbc12")],
            lambda *a: None, leader_brief=brief,
        )
        self.assertEqual(outcome, "done")
        leader_prompts = [t for p, t in prompts if p == "p1"]
        self.assertEqual(len(leader_prompts), 2)
        self.assertIn("正しい brief_ack がありません", leader_prompts[1])
        self.assertNotIn("warning", saved["plans"][-1])
        self.assertNotIn("## 警告", status_md)

    def test_leader_brief_ack_still_wrong_warns_and_keeps_a_valid_plan(self) -> None:
        brief = self._brief("leader.md")
        outcome, run, saved, status_md, prompts, *_ = self._run(
            [self._leader_plan("DONE", "wrongtoken"), lambda step, nonce: "not json"],
            lambda *a: None, leader_brief=brief,
        )
        self.assertEqual(outcome, "done")
        self.assertIn("brief_ack", saved["plans"][-1]["warning"])
        self.assertIn("リーダー step 1（attempt 1）", status_md)
        log = (run.run_dir / "team.log").read_text(encoding="utf-8")
        self.assertIn("event=brief-ack-mismatch role=leader", log)

    def test_validate_team_plan_rejects_non_string_brief_ack(self) -> None:
        text = json.dumps({
            "schema_version": 2, "nonce": "n1", "status": "DONE", "summary": "", "brief_ack": 1,
        })
        plan, errors = turns.validate_team_plan(text, nonce="n1", workers={}, used_ids=set())
        self.assertIsNone(plan)
        self.assertIn("brief_ack must be a string", errors)

    def test_brief_ack_match_needs_no_reask(self) -> None:
        (outcome, run, saved, status_md, *_), calls = self._brief_run(["BRIEF_ACK: Tok3nAbc12\n結果"])
        self.assertEqual(outcome, "done")
        self.assertEqual(len(calls), 1)
        self.assertEqual(saved["tasks"][0]["state"], "done")
        self.assertNotIn("warning", saved["tasks"][0])
        self.assertNotIn("## 警告", status_md)
        self.assertIn(str(self._brief()), calls[0])
        self.assertEqual(saved["members"][1]["brief_file"], str(self._brief()))

    def test_brief_ack_mismatch_is_reasked_once(self) -> None:
        (outcome, run, saved, status_md, *_), calls = self._brief_run(
            ["結果だけ", "BRIEF_ACK: Tok3nAbc12\n結果"]
        )
        self.assertEqual(outcome, "done")
        self.assertEqual(len(calls), 2)
        self.assertIn("BRIEF_ACK がありません", calls[1])
        self.assertEqual(saved["tasks"][0]["result"], "BRIEF_ACK: Tok3nAbc12\n結果")
        self.assertNotIn("warning", saved["tasks"][0])
        log = (run.run_dir / "team.log").read_text(encoding="utf-8")
        self.assertIn("event=brief-ack-reask", log)
        self.assertNotIn("event=brief-ack-mismatch", log)

    def test_brief_ack_still_wrong_after_reask_warns_and_continues(self) -> None:
        (outcome, run, saved, status_md, *_), calls = self._brief_run(
            ["BRIEF_ACK: wrongtoken", "BRIEF_ACK: stillwrong"]
        )
        self.assertEqual(outcome, "done")
        self.assertEqual(len(calls), 2)
        task = saved["tasks"][0]
        self.assertEqual(task["state"], "done")
        self.assertIn("BRIEF_ACK", task["warning"])
        self.assertIn("## 警告", status_md)
        self.assertIn("t1（attempt 1）", status_md)
        log = (run.run_dir / "team.log").read_text(encoding="utf-8")
        self.assertIn("event=brief-ack-mismatch", log)

    # -- replies and plans --------------------------------------------------
    def test_parse_team_reply(self) -> None:
        self.assertEqual(turns.parse_team_reply("", "n1"), ("missing", ""))
        self.assertEqual(turns.parse_team_reply(None, "n1"), ("missing", ""))
        self.assertEqual(turns.parse_team_reply("other\nbody", "n1"), ("mismatch", ""))
        self.assertEqual(
            turns.parse_team_reply("\nn1\nline 1\nline 2\nREPLY_END\n", "n1"),
            ("ok", "line 1\nline 2"),
        )

    def _workers(self):
        members = turns.build_team(
            [{"pane": "p1", "role": "leader"}, {"pane": "p2", "role": "impl"}]
        )
        return {m.role: m for m in members[1:]}

    def test_validate_team_plan(self) -> None:
        workers = self._workers()
        good = {
            "schema_version": 1,
            "nonce": "N",
            "status": "CONTINUE",
            "summary": "s",
            "tasks": [{"id": "t1", "to": "impl", "instructions": "do"}],
        }
        plan, errors = turns.validate_team_plan(
            json.dumps(good), nonce="N", workers=workers, used_ids=set()
        )
        self.assertEqual(errors, [])
        self.assertEqual(plan["tasks"][0]["to"], "impl")
        cases = [
            ({"nonce": "X"}, "nonce"),
            ({"schema_version": 3}, "schema_version"),
            ({"status": "MAYBE"}, "status"),
            ({"tasks": []}, "at least one task"),
            ({"tasks": [{"id": "t1", "to": "leader", "instructions": "x"}]}, "not the leader"),
            ({"tasks": [{"id": "t 1", "to": "impl", "instructions": "x"}]}, "id must match"),
            ({"tasks": [{"id": "t1", "to": "impl", "instructions": ""}]}, "instructions is required"),
            (
                {"tasks": [{"id": "t1", "to": "impl", "instructions": "a"},
                           {"id": "t1", "to": "impl", "instructions": "b"}]},
                "already used",
            ),
        ]
        for patch, message in cases:
            with self.subTest(message=message):
                plan, errors = turns.validate_team_plan(
                    json.dumps({**good, **patch}), nonce="N", workers=workers, used_ids=set()
                )
                self.assertIsNone(plan)
                self.assertTrue(any(message in e for e in errors), errors)
        _, errors = turns.validate_team_plan(
            json.dumps(good), nonce="N", workers=workers, used_ids={"t1"}
        )
        self.assertTrue(any("already used" in e for e in errors))
        self.assertEqual(
            turns.validate_team_plan("{", nonce="N", workers=workers, used_ids=set())[0], None
        )
        done, errors = turns.validate_team_plan(
            json.dumps({**good, "status": "DONE"}), nonce="N", workers=workers, used_ids=set()
        )
        self.assertEqual((done["status"], done["tasks"], errors), ("DONE", [], []))

    def test_v2_plan_checks_kinds_dependencies_and_cycles_without_changing_v1(self) -> None:
        impl = {"id": "impl", "to": "impl", "kind": "implement", "instructions": "edit"}
        review = {
            "id": "review", "to": "impl", "kind": "review",
            "depends_on": ["impl"], "instructions": "review",
        }

        def validate(version, tasks):
            return turns.validate_team_plan(
                json.dumps({"schema_version": version, "nonce": "N", "status": "CONTINUE", "tasks": tasks}),
                nonce="N", workers=self._workers(), used_ids={"old"},
            )

        old, errors = validate(1, [{**review, "kind": "unknown", "depends_on": ["old"]}])
        self.assertEqual(errors, [])
        self.assertEqual(old["tasks"], [{"id": "review", "to": "impl", "instructions": "review"}])
        new, errors = validate(2, [review, impl])
        self.assertEqual(errors, [])
        self.assertEqual(new["schema_version"], 2)
        self.assertEqual(new["tasks"][0], review)
        self.assertEqual(new["tasks"][1]["depends_on"], [])
        for tasks, expected in [
            ([impl, {**review, "kind": None}], "kind"),
            ([impl, {**review, "kind": "lint"}], "kind"),
            ([impl, {**review, "depends_on": "impl"}], "list of task IDs"),
            ([impl, {**review, "depends_on": ["old"]}], "unknown task ID 'old'"),
            ([{**impl, "depends_on": ["impl"]}], "cycle"),
            ([{**impl, "depends_on": ["review"]}, review], "cycle"),
        ]:
            with self.subTest(expected=expected):
                plan, errors = validate(2, tasks)
                self.assertIsNone(plan)
                self.assertIn(expected, errors[0])

    def test_parse_team_verdict_requires_standalone_verdict_and_reads_optional_reason(self) -> None:
        for body, expected in [
            ("本文\n  VERDICT: REVISE \n\tREASON: 引数を修正\n", ("REVISE", "引数を修正")),
            (" verdict ： revise\nReAson ： 引数を修正 ", ("REVISE", "引数を修正")),
            ("VERDICT : approve\nreason : イベントを確認", ("APPROVE", "イベントを確認")),
            ("```text\nVERDICT: REVISE\nREASON: 例\n```\nverdict: approve", ("APPROVE", "")),
            ("````text\n```\nVERDICT: REVISE\n````", (None, "")),
            ("```\nVERDICT: REVISE", (None, "")),
            ("VERDICT: APPROVE", ("APPROVE", "")),
            ("説明 VERDICT: REVISE\nVERDICT: APPROVE!", (None, "")),
            ("VERDICT: APPROVE\nVERDICT: REVISE", (None, "")),
            ("REASON: 詳細", (None, "詳細")),
        ]:
            with self.subTest(body=body):
                self.assertEqual(turns.parse_team_verdict(body), expected)

    # -- end to end ---------------------------------------------------------
    def _run(self, leader_plans, worker_reply, *, roles=(("impl", "write"), ("qa", "read")),
             before_step=None, steps=3, resume_args=None, before_resume=None, briefs=None,
             leader_brief=None):
        """Drive TeamRun with fake agents.

        *leader_plans* is a list of callables(step, nonce) -> dict|str written
        as plan.json; *worker_reply(role, nonce, text) -> str|None*.
        """
        members = turns.build_team(
            [{"pane": "p1", "role": "leader",
              **({"brief_file": str(leader_brief)} if leader_brief else {})}]
            + [
                {"pane": f"p{i + 2}", "role": r, "mode": m,
                 **({"brief_file": str(briefs[r])} if briefs and r in briefs else {})}
                for i, (r, m) in enumerate(roles)
            ]
        )
        for m in members:
            m.pane, m.name = m.pane_ref, m.pane_ref
        plans = list(leader_plans)
        active = {"writers": 0, "max_writers": 0}
        prompts = []

        def fake_prompt(herdr, pane, text, timeout_ms, env=None):
            prompts.append((pane, text))
            if pane == "p1":
                path = Path(re.search(r"ファイル (\S+plan\.json)", text).group(1))
                nonce = re.search(r"nonce は必ず (\w+) のまま", text).group(1)
                step = int(re.search(r"step (\d+)/", text).group(1))
                if before_step:
                    before_step(step)
                content = plans.pop(0)(step, nonce)
                path.write_text(
                    content if isinstance(content, str) else json.dumps(content),
                    encoding="utf-8",
                )
                return
            role = next(m.role for m in members if m.pane == pane)
            match = re.search(r"reply=(\S+)\]", text)
            if not match:  # reminder prompt
                match = re.search(r"ファイル (\S+reply\.md)", text)
            nonce = re.search(r"1 行目に(?:は必ず)? (\w+)", text).group(1)
            if role == "impl":
                active["writers"] += 1
                active["max_writers"] = max(active["max_writers"], active["writers"])
                time.sleep(0.01)
                active["writers"] -= 1
            reply = worker_reply(role, nonce, text)
            if reply is not None:
                Path(match.group(1)).write_text(reply, encoding="utf-8")

        def read_file(path, **kwargs):
            try:
                return Path(path).read_text(encoding="utf-8")
            except OSError:
                return None

        run_dir = Path(tempfile.mkdtemp(dir=self._tmp.name))

        def resolve_pane(herdr, pane_ref, **kwargs):
            return pane_ref

        with mock.patch.object(turns, "prompt_and_wait", side_effect=fake_prompt), \
                mock.patch.object(turns, "wait_for_stable_file", side_effect=read_file), \
                mock.patch.object(turns, "create_reader_snapshot", return_value=None), \
                mock.patch.object(turns, "interrupt_agent_if_busy"), \
                mock.patch.object(turns, "resolve_pane_by_name", side_effect=resolve_pane), \
                mock.patch.object(turns, "_dialog_require_agent"), \
                mock.patch.object(turns, "notify_herdr"), \
                mock.patch.object(turns, "herdr_run") as herdr_run:
            run = turns.TeamRun(
                herdr="h", goal="g", members=members, run_dir=run_dir, steps=steps,
                timeout_ms=1000, workdir=run_dir,
            )
            outcome = run.run()
            run.clear_display()
            if resume_args is not None:
                if before_resume:
                    before_resume(run_dir, outcome)
                opts = turns.extract_turn_team_argv(
                    ["turn-team", "resume", "--run-dir", str(run_dir), *resume_args]
                )
                self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 0)
            saved = json.loads((run_dir / "tasks.json").read_text(encoding="utf-8"))
            status_md = (run_dir / "status.md").read_text(encoding="utf-8")
            outcome = saved["outcome"]
        return outcome, run, saved, status_md, prompts, active, herdr_run

    @staticmethod
    def _plan(status, tasks=(), *, version=1):
        return lambda step, nonce: {
            "schema_version": version, "nonce": nonce, "status": status,
            "summary": f"step {step}", "tasks": list(tasks),
        }

    @staticmethod
    def _revision_tasks(prefix=""):
        return [
            {
                "id": f"{prefix}verify", "to": "qa", "kind": "verify",
                "depends_on": [f"{prefix}impl"], "instructions": "検証する",
            },
            {"id": f"{prefix}impl", "to": "impl", "kind": "implement", "instructions": "実装する"},
        ]

    def test_v2_revise_retries_implementation_then_verification_and_stops_on_approve(self) -> None:
        dispatched = []

        def reply(role, nonce, prompt):
            attempt = int(re.search(r"attempt=(\d+)", prompt)[1])
            dispatched.append((role, attempt))
            if attempt == 2:
                self.assertLess(prompt.index("差し戻しの理由: 引数を修正"), prompt.index("する\n"))
            if role == "qa":
                self.assertIn("VERDICT: APPROVE", prompt)
                body = "VERDICT: REVISE\nREASON: 引数を修正" if attempt == 1 else "VERDICT: APPROVE"
            else:
                body = f"実装 {attempt}"
            return f"{nonce}\n{body}\nREPLY_END\n"

        outcome, run, saved, status, prompts, *_ = self._run(
            [self._plan("CONTINUE", self._revision_tasks(), version=2), self._plan("DONE")],
            reply,
        )
        self.assertEqual(outcome, "done")
        self.assertEqual(dispatched, [("impl", 1), ("qa", 1), ("impl", 2), ("qa", 2)])
        tasks = {task["id"]: task for task in saved["tasks"]}
        self.assertEqual((tasks["verify"]["attempt"], tasks["verify"]["verdict"]), (2, "APPROVE"))
        self.assertEqual(tasks["verify"]["depends_on"], ["impl"])
        self.assertEqual(tasks["impl"]["instructions"], "実装する")
        for task_id, original in [("impl", "実装 1"), ("verify", "VERDICT: REVISE")]:
            first = run.case_dir / "tasks" / task_id / "attempt-1/reply.md"
            self.assertIn(original, first.read_text(encoding="utf-8"))
            self.assertTrue(first.parent.with_name("attempt-2").joinpath("reply.md").is_file())
        self.assertIn("| attempt | verdict |", status)
        self.assertIn("| 2 | APPROVE |", status)
        self.assertIn("VERDICT: APPROVE / REASON: なし", prompts[-1][1])

    def test_v2_revise_stops_after_two_retries_and_passes_final_reason_to_leader(self) -> None:
        def reply(role, nonce, prompt):
            attempt = re.search(r"attempt=(\d+)", prompt)[1]
            return f"{nonce}\nVERDICT: REVISE\nREASON: 修正 {attempt}\n" if role == "qa" else f"{nonce}\nok\n"

        tasks = self._revision_tasks() + [{
            "id": "follow", "to": "qa", "depends_on": ["verify"], "instructions": "承認後に進む",
        }]
        outcome, run, saved, _, prompts, *_ = self._run(
            [self._plan("CONTINUE", tasks, version=2), self._plan("STOP")], reply,
        )
        self.assertEqual(outcome, "stopped-by-leader")
        self.assertEqual([(t["id"], t["attempt"]) for t in saved["tasks"]], [
            ("verify", 3), ("impl", 3), ("follow", 1),
        ])
        self.assertEqual(saved["tasks"][2]["state"], "held")
        self.assertFalse((run.case_dir / "tasks/verify/attempt-4").exists())
        self.assertIn("attempt: 3", prompts[-1][1])
        self.assertIn("VERDICT: REVISE / REASON: 修正 3", prompts[-1][1])

    def test_v2_checks_have_separate_retry_budgets_and_hold_only_their_component(self) -> None:
        first = self._revision_tasks("first-")
        first[0]["kind"] = "review"
        tasks = first + self._revision_tasks("second-") + [
            {"id": "shared", "to": "qa", "depends_on": ["first-impl"], "instructions": "後続作業の準備"},
            {"id": "sibling", "to": "qa", "depends_on": ["shared"], "instructions": "後続作業"},
            {"id": "first-follow", "to": "qa", "depends_on": ["first-verify"], "instructions": "承認後に進む"},
            {"id": "second-follow", "to": "qa", "depends_on": ["second-verify"], "instructions": "承認後に進む"},
        ]
        for missing in (False, True):
            with self.subTest(missing=missing):
                def reply(role, nonce, prompt):
                    task_id, attempt = re.search(r"task=([^ ]+) attempt=(\d+)", prompt).groups()
                    if task_id == "first-verify":
                        return f"{nonce}\n本文\n" if missing else f"{nonce}\nVERDICT: REVISE\n"
                    if task_id == "second-verify":
                        verdict = "APPROVE" if attempt == "3" else "REVISE"
                        return f"{nonce}\nVERDICT: {verdict}\n"
                    return f"{nonce}\nok\n"

                _, _, saved, _, _, *_ = self._run(
                    [self._plan("CONTINUE", tasks, version=2), self._plan("STOP")], reply,
                )
                by_id = {task["id"]: task for task in saved["tasks"]}
                self.assertEqual(by_id["first-verify"]["attempt"], 1 if missing else 3)
                self.assertEqual(by_id["second-verify"]["attempt"], 3)
                self.assertEqual(by_id["second-verify"]["verdict"], "APPROVE")
                self.assertEqual(by_id["shared"]["state"], "done")
                self.assertEqual(by_id["sibling"]["state"], "held")
                self.assertEqual(by_id["first-follow"]["state"], "held")
                self.assertEqual(by_id["second-follow"]["state"], "done")

    def test_v2_revise_falls_back_to_write_dependencies_without_kind(self) -> None:
        for writer in (True, False):
            with self.subTest(writer=writer):
                tasks = self._revision_tasks()
                tasks[1].pop("kind")
                tasks[1]["to"] = "impl" if writer else "qa"

                def reply(role, nonce, prompt):
                    if "task=verify " in prompt:
                        verdict = "REVISE" if "attempt=1 " in prompt else "APPROVE"
                        return f"{nonce}\nVERDICT: {verdict}\n"
                    return f"{nonce}\nok\n"

                _, _, saved, _, prompts, *_ = self._run(
                    [self._plan("CONTINUE", tasks, version=2), self._plan("STOP")], reply,
                )
                check, impl = saved["tasks"]
                if writer:
                    self.assertEqual((check["attempt"], impl["attempt"], check["verdict"]), (2, 2, "APPROVE"))
                else:
                    self.assertEqual((check["attempt"], impl["attempt"], check["verdict"]), (1, 1, "REVISE"))
                    self.assertEqual(check["error"], "差し戻し先の実装タスクがありません")
                    self.assertIn(check["error"], prompts[-1][1])

    def test_v2_conflicting_verdict_and_reason_are_reported_to_leader(self) -> None:
        _, _, saved, _, prompts, *_ = self._run(
            [self._plan("CONTINUE", self._revision_tasks(), version=2), self._plan("STOP")],
            lambda role, nonce, text: (
                f"{nonce}\nverdict: approve\nVERDICT ： REVISE\nreason: 一つ\nREASON : 二つ\n"
                if role == "qa" else f"{nonce}\nok\n"
            ),
        )
        check = saved["tasks"][0]
        self.assertNotIn("verdict", check)
        self.assertNotIn("reason", check)
        self.assertEqual(check["attempt"], 1)
        for field in ("VERDICT", "REASON"):
            error = f"複数の {field} が矛盾しています"
            self.assertIn(error, check["error"])
            self.assertIn(error, prompts[-1][1])

    def test_resume_loads_v2_fields_and_runs_the_next_v2_plan(self) -> None:
        outcome, _, saved, _, prompts, *_ = self._run(
            [
                self._plan("CONTINUE", self._revision_tasks(), version=2),
                self._plan("CONTINUE", self._revision_tasks("next-"), version=2),
                self._plan("DONE"),
            ],
            lambda role, nonce, text: f"{nonce}\nVERDICT: APPROVE\nREASON: 確認済み\n",
            steps=1, resume_args=[],
        )
        self.assertEqual(outcome, "done")
        self.assertEqual([p["step"] for p in saved["plans"]], [1, 2, 3])
        self.assertEqual([t["verdict"] for t in saved["tasks"] if t["kind"] == "verify"], ["APPROVE", "APPROVE"])
        resumed = [text for pane, text in prompts if pane == "p1"][1]
        self.assertIn("前回までの要約", resumed)
        self.assertIn("VERDICT: APPROVE / REASON: 確認済み", resumed)
        self.assertIn('"schema_version": 2', resumed)

    def test_team_record_tracks_latest_plan_and_task_timestamps_across_resume(self) -> None:
        prior_task_times = {}

        def capture_saved(run_dir, outcome):
            record = json.loads((run_dir / "tasks.json").read_text(encoding="utf-8"))
            self.assertEqual(record["steps"], 1)
            self.assertEqual(record["current_plan"], {"step": 1, "status": "CONTINUE", "summary": "step 1"})
            self.assertIsNotNone(datetime.fromisoformat(record["updated_at"]).tzinfo)
            for task in record["tasks"]:
                prior_task_times[task["id"]] = task["updated_at"]
                self.assertIsNotNone(datetime.fromisoformat(task["updated_at"]).tzinfo)
                self.assertLessEqual(task["updated_at"], record["updated_at"])

        outcome, _, record, _, _, *_ = self._run(
            [self._plan("CONTINUE", self._revision_tasks(), version=2), self._plan("DONE")],
            lambda role, nonce, text: f"{nonce}\nVERDICT: APPROVE\n",
            steps=1, resume_args=["--extra-steps", "2"], before_resume=capture_saved,
        )
        self.assertEqual(outcome, "done")
        self.assertEqual(record["steps"], 3)
        self.assertEqual(record["current_plan"], {"step": 2, "status": "DONE", "summary": "step 2"})
        self.assertEqual({task["id"]: task["updated_at"] for task in record["tasks"]}, prior_task_times)

    def test_v2_missing_verdict_leaves_dependent_task_for_leader(self) -> None:
        tasks = self._revision_tasks() + [{
            "id": "follow", "to": "qa", "depends_on": ["verify"], "instructions": "承認後に進む",
        }]
        outcome, _, saved, _, prompts, *_ = self._run(
            [self._plan("CONTINUE", tasks, version=2), self._plan("STOP")],
            lambda role, nonce, text: f"{nonce}\nREASON: 判断できません\n",
        )
        self.assertEqual(outcome, "stopped-by-leader")
        self.assertEqual([t["state"] for t in saved["tasks"]], ["done", "done", "held"])
        self.assertIn("VERDICT: なし / REASON: 判断できません", prompts[-1][1])

    def test_v2_revision_invalidates_a_previous_check_of_the_same_implementation(self) -> None:
        tasks = self._revision_tasks() + [
            {"id": "review", "to": "qa", "kind": "review", "depends_on": ["impl"], "instructions": "レビュー"},
            {"id": "follow", "to": "qa", "depends_on": ["verify"], "instructions": "承認後に進む"},
        ]

        def reply(role, nonce, prompt):
            if "task=review attempt=1" in prompt:
                return f"{nonce}\nVERDICT: REVISE\nREASON: 修正が必要\n"
            return f"{nonce}\nVERDICT: APPROVE\n"

        outcome, _, saved, _, prompts, *_ = self._run(
            [self._plan("CONTINUE", tasks, version=2), self._plan("STOP")], reply,
        )
        self.assertEqual(outcome, "stopped-by-leader")
        self.assertEqual(saved["tasks"][2]["verdict"], "APPROVE")
        self.assertNotIn("verdict", saved["tasks"][0])
        self.assertEqual(saved["tasks"][3]["state"], "held")
        self.assertIn("承認後に依存タスクが再実行されたため、再確認が必要です", prompts[-1][1])

    def test_two_steps_dispatch_in_parallel_and_finish(self) -> None:
        plans = [
            self._plan("CONTINUE", [
                {"id": "a1", "to": "impl", "instructions": "implement"},
                {"id": "a2", "to": "impl", "instructions": "more"},
                {"id": "q1", "to": "qa", "instructions": "prepare tests"},
            ]),
            self._plan("DONE"),
        ]
        outcome, run, saved, status_md, prompts, active, herdr_run = self._run(
            plans, lambda role, nonce, text: f"{nonce}\n{role} ok\nREPLY_END\n"
        )
        self.assertEqual(outcome, "done")
        self.assertEqual([t["state"] for t in saved["tasks"]], ["done", "done", "done"])
        self.assertEqual(saved["tasks"][0]["result"], "impl ok")
        self.assertEqual(active["max_writers"], 1)
        self.assertIn("| 1 | q1 | qa | done |", status_md)
        self.assertIn("| 1 | a1 | 実装（impl） | done |", status_md)
        leader_second = [t for p, t in prompts if p == "p1"][1]
        self.assertIn("a1（impl）: done", leader_second)
        self.assertIn("impl ok", leader_second)
        worker_prompt = next(t for p, t in prompts if p == "p3")
        self.assertIn("task=q1", worker_prompt)
        self.assertIn("ファイルを編集しないでください", worker_prompt)
        cleared = [c.args[1][2] for c in herdr_run.call_args_list if "--clear-token" in c.args[1]]
        self.assertEqual(sorted(cleared), ["p1", "p2", "p3"])

    def test_resume_step_limit_preserves_history_and_continues_numbering(self) -> None:
        task = {"id": "t1", "to": "impl", "instructions": "implement"}
        previous_files = {}
        previous_log = b""

        def before_resume(run_dir, outcome):
            nonlocal previous_log
            self.assertEqual(outcome, "step-limit")
            # Exercise a legacy run record and an unindexed task directory.
            path = run_dir / "tasks.json"
            saved = json.loads(path.read_text(encoding="utf-8"))
            del saved["outcome"], saved["timeout_ms"], saved["workdir"]
            del saved["steps"], saved["updated_at"], saved["current_plan"]
            for task in saved["tasks"]:
                del task["updated_at"]
            for member in saved["members"]:
                del member["instructions"], member["deliverable"], member["report_to"]
            path.write_text(json.dumps(saved), encoding="utf-8")
            orphan = run_dir / "cases/main/tasks/orphan/attempt-1/reply.md"
            orphan.parent.mkdir(parents=True)
            orphan.write_text("existing reply", encoding="utf-8")
            previous_files.update(
                (path, path.read_bytes())
                for path in (run_dir / "cases").rglob("*") if path.is_file()
            )
            previous_log = (run_dir / "team.log").read_bytes()

        outcome, run, saved, _, prompts, *_ = self._run(
            [
                self._plan("CONTINUE", [task]),
                self._plan("CONTINUE", [{**task, "id": "t2"}]),
                self._plan("CONTINUE", [task, {**task, "id": "orphan"}]),
                self._plan("DONE"),
            ],
            lambda role, nonce, text: f"{nonce}\n実装結果\nREPLY_END\n",
            steps=2, resume_args=[], before_resume=before_resume,
        )
        self.assertEqual(outcome, "done")
        self.assertEqual([plan["step"] for plan in saved["plans"]], [1, 2, 3, 3])
        self.assertEqual([task["id"] for task in saved["tasks"]], ["t1", "t2"])
        self.assertEqual(saved["tasks"][0]["result"], "実装結果")
        self.assertTrue((run.case_dir / "steps/03/attempt-2/plan.json").is_file())
        for path, contents in previous_files.items():
            self.assertEqual(path.read_bytes(), contents, path)
        self.assertTrue((run.run_dir / "team.log").read_bytes().startswith(previous_log))
        leader_prompts = [text for pane, text in prompts if pane == "p1"]
        self.assertIn("これが最後の step。未完了なら ASK で延長を求めること", leader_prompts[1])
        resumed_prompt = leader_prompts[2]
        self.assertIn("[チーム運営 step 3/5]", resumed_prompt)
        self.assertIn("チームを再開しました", resumed_prompt)
        self.assertIn("前回までの要約", resumed_prompt)
        for plan in saved["plans"][:2]:
            self.assertIn(plan["summary"], resumed_prompt)
            self.assertIn(plan["path"], resumed_prompt)
        for task in saved["tasks"]:
            self.assertIn(task["reply_path"], resumed_prompt)
        self.assertIn("実装結果", resumed_prompt)
        self.assertIn("t1' is already used", leader_prompts[3])
        self.assertIn("orphan' is already used", leader_prompts[3])

    def test_resume_ask_delivers_owner_reply_with_previous_summary(self) -> None:
        reply = "この方針で進めてください。\n確認済みです。"
        reply_file = Path(self._tmp.name) / "owner reply.txt"
        reply_file.write_text(reply, encoding="utf-8-sig")

        def before_resume(run_dir, outcome):
            self.assertEqual(outcome, "asking")
            status = (run_dir / "status.md").read_text(encoding="utf-8")
            self.assertIn("step 1", status)
            self.assertIn("再開コマンドの例", status)
            self.assertIn(f"herdr-turns turn-team resume --run-dir {run_dir}", status)
            self.assertIn("--owner-reply 'ここに返信を書く'", status)
            self.assertIn("--owner-reply-file ./reply.txt", status)

        for reply_args in (["--owner-reply", reply], ["--owner-reply-file", str(reply_file)]):
            with self.subTest(option=reply_args[0]):
                outcome, _, _, _, prompts, *_ = self._run(
                    [self._plan("ASK"), self._plan("DONE")], lambda *args: None,
                    resume_args=reply_args, before_resume=before_resume,
                )
                self.assertEqual(outcome, "done")
                resumed_prompt = prompts[1][1]
                self.assertIn("ASK step 1", resumed_prompt)
                self.assertIn(f"ユーザーの返信: {reply}", resumed_prompt)

    def test_team_log_records_plan_and_task_lifecycle(self) -> None:
        def timeout(*args):
            raise TimeoutError("timeout")

        _, run, _, _, _, *_ = self._run(
            [
                lambda step, nonce: "invalid",
                self._plan("CONTINUE", [{"id": "t1", "to": "impl", "instructions": "x"}]),
                self._plan("DONE"),
            ],
            timeout,
        )
        lines = (run.run_dir / "team.log").read_text(encoding="utf-8").splitlines()
        for line in lines:
            self.assertRegex(line, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d ")
        events = [line.split(" ", 1)[1] for line in lines]
        self.assertEqual(events, [
            "step=1 event=start limit=3",
            "step=1 plan=invalid attempt=1 errors=['plan is not valid JSON: Expecting value: line 1 column 1 (char 0)']",
            "step=1 plan=accepted attempt=2 status=CONTINUE",
            "step=1 task=t1 event=start role=impl",
            "step=1 task=t1 event=timeout",
            "step=1 task=t1 event=complete state=failed",
            "step=2 event=start limit=3",
            "step=2 plan=accepted attempt=1 status=DONE",
            "outcome=done",
        ])

    def test_resume_daemon_passes_boundary_steps_and_external_reply_file(self) -> None:
        _, run, _, _, _, *_ = self._run([self._plan("STOP")], lambda *args: None)
        reply_file = run.run_dir / "owner reply.txt"
        reply_file.write_text("続けてください", encoding="utf-8")
        opts = turns.extract_turn_team_argv([
            "turn-team", "resume", "--run-dir", str(run.run_dir), "--extra-steps", "19",
            "--owner-reply-file", str(reply_file), "--daemon",
        ])
        with mock.patch.object(turns, "resolve_team_panes"), \
                mock.patch.object(turns, "check_team_panes_free"), \
                mock.patch.object(turns.subprocess, "Popen") as popen, mock.patch("builtins.print"):
            popen.return_value.pid = 123
            self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 0)
        child = turns.extract_turn_team_argv(popen.call_args.args[0][2:])
        self.assertFalse(child["daemon"])
        self.assertEqual(child["run_dir"], run.run_dir)
        self.assertEqual(child["owner_reply_file"], reply_file)
        self.assertEqual(child["extra_steps"], 19)
        resumed = turns.TeamRun.from_saved(
            herdr="h", run_dir=run.run_dir, extra_steps=child["extra_steps"], owner_reply=None
        )
        self.assertEqual(resumed.steps, 20)
        self.assertEqual(resumed.previous_step, 1)
        self.assertEqual(resumed.timeout_ms, 1000)
        self.assertEqual(resumed.workdir, run.run_dir)
        self.assertEqual(resumed.goal, "g")

    def test_team_log_failure_warns_once_and_does_not_interrupt_tasks(self) -> None:
        original_open = Path.open

        def open_file(path, *args, **kwargs):
            if path.name == "team.log":
                raise OSError("disk full")
            return original_open(path, *args, **kwargs)

        tasks = [
            {"id": task_id, "to": "impl", "instructions": "x"}
            for task_id in ("t1", "t2")
        ]
        for broken_stderr in (False, True):
            with self.subTest(broken_stderr=broken_stderr), \
                    mock.patch.object(Path, "open", open_file), redirect_stderr(io.StringIO()) as stderr:
                if broken_stderr:
                    stderr.write = mock.Mock(side_effect=BrokenPipeError("stderr closed"))
                outcome, _, saved, _, _, _, herdr_run = self._run(
                    [self._plan("CONTINUE", tasks), self._plan("DONE")],
                    lambda role, nonce, text: f"{nonce}\nok\n",
                )
                if broken_stderr:
                    stderr.write.assert_called_once()
                else:
                    self.assertEqual(stderr.getvalue().count("team.log に書き込めません"), 1)
            self.assertEqual(outcome, "done")
            self.assertEqual([task["state"] for task in saved["tasks"]], ["done", "done"])
            idle = [
                call for call in herdr_run.call_args_list
                if "herdr_team=待機中" in call.args[1]
            ]
            self.assertEqual(len(idle), 2)

    def test_resume_rejects_excess_steps_and_notifies(self) -> None:
        _, run, _, _, _, *_ = self._run([self._plan("STOP")], lambda *args: None)
        (run.case_dir / "steps/19").mkdir()
        for existing_step, extra, remaining in [(19, 2, 1), (20, None, 0)]:
            with self.subTest(existing_step=existing_step):
                if existing_step == 20:
                    (run.case_dir / "steps/20").mkdir()
                opts = {"action": "resume", "run_dir": run.run_dir, "extra_steps": extra}
                expected = f"延長できるのはあと {remaining} step までです"
                with mock.patch.object(turns, "notify_herdr") as notify, \
                        mock.patch.object(turns, "resolve_team_panes") as resolve, \
                        redirect_stderr(io.StringIO()) as stderr:
                    self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 2)
                self.assertIn(expected, stderr.getvalue())
                self.assertEqual(notify.call_args.args[2], expected)
                resolve.assert_not_called()
                self.assertFalse((run.run_dir / ".runner-lock").exists())
                if existing_step == 19:
                    default = turns.TeamRun.from_saved(
                        herdr="h", run_dir=run.run_dir, extra_steps=None, owner_reply=None
                    )
                    self.assertEqual(default.steps, 20)

    def test_resume_refuses_live_runner_lock_with_recovery_instructions(self) -> None:
        run_dir = Path(self._tmp.name)
        opts = {"action": "resume", "run_dir": run_dir}
        with turns.claim_team_run(run_dir), mock.patch.object(turns, "notify_herdr") as notify, \
                redirect_stderr(io.StringIO()) as stderr:
            owner, = (run_dir / ".runner-lock").iterdir()
            data = json.loads(owner.read_text(encoding="utf-8"))
            self.assertEqual(data["pid"], os.getpid())
            self.assertIsInstance(datetime.fromisoformat(data["started"]), datetime)
            self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 2)
            self.assertTrue(owner.exists())
        self.assertIn(f"PID {os.getpid()}", stderr.getvalue())
        self.assertIn("herdr-turns turn-team stop", notify.call_args.args[2])
        self.assertFalse((run_dir / ".runner-lock").exists())

    def test_resume_reclaims_stale_lock_and_recovers_interrupted_run(self) -> None:
        def interrupted(run_dir, outcome):
            path = run_dir / "tasks.json"
            saved = json.loads(path.read_text(encoding="utf-8"))
            saved["outcome"] = "running"
            path.write_text(json.dumps(saved), encoding="utf-8")
            lock_dir = run_dir / ".runner-lock"
            lock_dir.mkdir()
            (lock_dir / "owner-dead.json").write_text(
                '{"pid": 424242, "started": "2000-01-01T00:00:00"}', encoding="utf-8"
            )

        with mock.patch.object(turns, "_pid_is_running", return_value=False):
            outcome, run, _, _, prompts, *_ = self._run(
                [self._plan("STOP"), self._plan("DONE")], lambda *args: None,
                resume_args=[], before_resume=interrupted,
            )
        self.assertEqual(outcome, "done")
        self.assertIn("前回の終了理由: failed", prompts[1][1])
        self.assertIn("前回の進行役が実行中に終了しました", prompts[1][1])
        self.assertFalse((run.run_dir / ".runner-lock").exists())

    def test_resume_from_invalid_plan_includes_validation_error(self) -> None:
        bad = lambda step, nonce: "not json"
        outcome, _, _, _, prompts, *_ = self._run(
            [bad, bad, self._plan("DONE")], lambda *args: None, resume_args=[],
        )
        self.assertEqual(outcome, "done")
        self.assertIn("前回の終了理由: plan-invalid", prompts[2][1])
        self.assertIn("plan is not valid JSON", prompts[2][1])

    def test_resume_from_failed_run_includes_timeout_reason(self) -> None:
        run_dir = Path(self._tmp.name) / "timeout"
        opts = turns.extract_turn_team_argv([
            "turn-team", "start", "--run-dir", str(run_dir),
            "--leader", "p1", "--member", "p2=impl", "--goal", "g",
        ])
        with mock.patch.object(turns, "resolve_pane_by_name", side_effect=lambda h, pane, **kw: pane), \
                mock.patch.object(turns, "_dialog_require_agent"), \
                mock.patch.object(turns, "notify_herdr"), mock.patch.object(turns, "herdr_run"), \
                mock.patch.object(turns, "prompt_and_wait", side_effect=TimeoutError("leader timed out")), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 1)
        resumed = turns.TeamRun.from_saved(
            herdr="h", run_dir=run_dir, extra_steps=None, owner_reply=None
        )
        self.assertEqual(resumed.previous_step, 1)
        self.assertIn("前回の終了理由: failed", resumed.resume_context())
        self.assertIn("leader timed out", resumed.resume_context())

    def test_resume_reports_missing_directory_and_invalid_reply_encoding(self) -> None:
        root = Path(self._tmp.name)
        reply_file = root / "owner-reply-invalid.txt"
        reply_file.write_bytes(b"\xff\xfe")
        for run_dir, expected in [
            (root / "missing", "run_dir が見つかりません"),
            (root, "返信ファイルは UTF-8 で保存してください"),
        ]:
            with self.subTest(run_dir=run_dir), mock.patch.object(turns, "notify_herdr") as notify, \
                    redirect_stderr(io.StringIO()) as stderr:
                opts = {"action": "resume", "run_dir": run_dir, "owner_reply_file": reply_file}
                self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 2)
                self.assertIn(expected, stderr.getvalue())
                self.assertIn(expected, notify.call_args.args[2])
            self.assertFalse((run_dir / ".runner-lock").exists())
        self.assertTrue(reply_file.exists())

    def test_daemon_hands_off_inline_reply_by_temp_file_even_when_log_cannot_open(self) -> None:
        _, run, _, _, _, *_ = self._run([self._plan("ASK")], lambda *args: None)
        log_path = run.run_dir / "team.log"
        log_path.unlink()
        log_path.mkdir()
        reply = "長文の返信\n'quote' " * 1000
        opts = {"action": "resume", "run_dir": run.run_dir, "owner_reply": reply, "daemon": True}
        with mock.patch.object(turns, "resolve_team_panes"), \
                mock.patch.object(turns, "check_team_panes_free"), \
                mock.patch.object(turns.subprocess, "Popen", return_value=mock.Mock(pid=123)) as popen, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 0)
        child = turns.extract_turn_team_argv(popen.call_args.args[0][2:])
        reply_file = child["owner_reply_file"]
        self.assertIsNone(child["owner_reply"])
        self.assertNotIn(reply, " ".join(popen.call_args.args[0]))
        self.assertEqual(reply_file.parent, run.run_dir)
        self.assertEqual(reply_file.read_text(encoding="utf-8-sig"), reply)
        self.assertIs(popen.call_args.kwargs["stdout"], turns.sys.stderr)

        def finish(resumed):
            self.assertEqual(resumed.owner_reply, reply)
            self.assertFalse(reply_file.exists())
            resumed.outcome = "done"
            return "done"

        with mock.patch.dict(os.environ, popen.call_args.kwargs["env"], clear=True), \
                mock.patch.object(turns, "resolve_team_panes"), \
                mock.patch.object(turns.TeamRun, "run", finish), \
                mock.patch.object(turns, "notify_herdr"), mock.patch.object(turns, "herdr_run"):
            self.assertEqual(turns.run_turn_team(herdr="h", opts=child), 0)
        self.assertFalse(reply_file.exists())

    def test_resume_consumes_only_managed_reply_files_in_the_run_directory(self) -> None:
        _, run, _, _, _, *_ = self._run([self._plan("ASK")], lambda *args: None)
        managed = run.run_dir / "owner-reply-ui.txt"
        external = run.run_dir.parent / "owner-reply-external.txt"
        ordinary = run.run_dir / "notes.txt"
        for path in (managed, external, ordinary):
            path.write_text("続けてください", encoding="utf-8")
        paths = [managed, external, ordinary]
        if os.name != "nt":
            alias = run.run_dir / "owner-reply-alias.txt"
            alias.symlink_to(external)
            paths.append(alias)
        def finish(resumed):
            self.assertEqual(resumed.owner_reply, "続けてください")
            resumed.outcome = "asking"
            return "asking"

        def resolve(herdr, members, **kwargs):
            for member in members:
                member.pane = member.name = member.pane_ref

        with mock.patch.object(turns, "notify_herdr"), mock.patch.object(turns, "herdr_run"), \
                mock.patch.object(turns, "resolve_team_panes", side_effect=resolve), \
                mock.patch.object(turns, "check_team_panes_free"), \
                mock.patch.object(turns.TeamRun, "run", finish):
            for path in paths:
                with self.subTest(path=path):
                    opts = {"action": "resume", "run_dir": run.run_dir, "owner_reply_file": path}
                    self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 1)
                    self.assertEqual(path.exists(), path != managed)

    def test_resume_keeps_managed_reply_on_rejection_and_consumes_it_on_retry(self) -> None:
        for rejection in ("outcome", "steps", "panes", "register", "lock"):
            with self.subTest(rejection=rejection):
                _, run, _, _, _, *_ = self._run([self._plan("ASK")], lambda *args: None)
                reply = run.run_dir / "owner-reply-ui.txt"
                reply.write_text("再試行する", encoding="utf-8")
                opts = {"action": "resume", "run_dir": run.run_dir, "owner_reply_file": reply}
                with mock.patch.object(turns, "notify_herdr"), mock.patch.object(turns, "herdr_run"), \
                        mock.patch.object(turns, "resolve_team_panes") as resolve, \
                        mock.patch.object(turns, "check_team_panes_free"), \
                        redirect_stderr(io.StringIO()):
                    if rejection == "outcome":
                        record = run.run_dir / "tasks.json"
                        saved = record.read_text(encoding="utf-8")
                        record.write_text(json.dumps({**json.loads(saved), "outcome": "done"}), encoding="utf-8")
                        self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 2)
                        record.write_text(saved, encoding="utf-8")
                    elif rejection == "steps":
                        self.assertEqual(turns.run_turn_team(herdr="h", opts={**opts, "extra_steps": 99}), 2)
                    elif rejection == "panes":
                        resolve.side_effect = RuntimeError("pane unavailable")
                        self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 2)
                        resolve.side_effect = None
                    elif rejection == "register":
                        with mock.patch.object(turns, "_register_runner", side_effect=RuntimeError("busy")):
                            self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 1)
                    else:
                        with turns.claim_team_run(run.run_dir):
                            self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 2)
                    self.assertEqual(reply.read_text(encoding="utf-8"), "再試行する")

                    def finish(resumed):
                        self.assertEqual(resumed.owner_reply, "再試行する")
                        self.assertFalse(reply.exists())
                        resumed.outcome = "done"
                        return "done"

                    with mock.patch.object(turns.TeamRun, "run", finish):
                        self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 0)

    def test_resume_daemon_reports_registration_and_lock_race_to_launcher(self) -> None:
        for rejected in (False, True):
            with self.subTest(rejected=rejected):
                _, run, _, _, _, *_ = self._run([self._plan("STOP")], lambda *args: None)
                record_path = run.run_dir / "tasks.json"
                record = json.loads(record_path.read_text(encoding="utf-8"))
                record["schema_version"] = 2
                record_path.write_text(json.dumps(record), encoding="utf-8")

                def spawn(argv, *, env, **kwargs):
                    child = turns.extract_turn_team_argv(argv[2:])
                    self.assertNotIn(turns.TEAM_WAIT_FOR_START_ENV, env)
                    with mock.patch.dict(os.environ, env, clear=True), redirect_stderr(io.StringIO()):
                        if rejected:
                            with turns.claim_team_run(run.run_dir):
                                self.assertEqual(turns.run_turn_team(herdr="h", opts=child), 2)
                        else:
                            self.assertEqual(turns.run_turn_team(herdr="h", opts=child), 0)
                    return mock.Mock(pid=123, poll=mock.Mock(return_value=None))

                def finish(resumed):
                    resumed.outcome = "done"
                    return "done"

                opts = {"action": "resume", "run_dir": run.run_dir, "daemon": True, "owner_reply": "続行"}
                with mock.patch.dict(os.environ, {turns.TEAM_WAIT_FOR_START_ENV: "1"}), \
                        mock.patch.object(turns, "resolve_team_panes"), \
                        mock.patch.object(turns, "check_team_panes_free"), \
                        mock.patch.object(turns, "notify_herdr"), mock.patch.object(turns, "herdr_run"), \
                        mock.patch.object(turns.TeamRun, "run", finish), \
                        mock.patch.object(turns.subprocess, "Popen", side_effect=spawn), \
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr:
                    self.assertEqual(turns.run_turn_team(herdr="h", opts=opts), 2 if rejected else 0)
                if rejected:
                    self.assertIn("herdr-turns turn-team stop", stderr.getvalue())
                    reply, = run.run_dir.glob("owner-reply-*.txt")
                    self.assertEqual(reply.read_text(encoding="utf-8-sig"), "続行")
                    self.assertIn(str(reply), stderr.getvalue())
                else:
                    self.assertEqual(list(run.run_dir.glob("owner-reply-*.txt")), [])
                self.assertEqual(list(run.run_dir.glob(".runner-start-*")), [])

    def test_invalid_plan_gets_one_retry_then_stops(self) -> None:
        bad = lambda step, nonce: "not json"
        outcome, run, saved, *_ = self._run([bad, bad], lambda *a: None)
        self.assertEqual(outcome, "plan-invalid")
        self.assertEqual(saved["tasks"], [])
        self.assertEqual(len(saved["plans"]), 2)
        outcome, _, _, _, prompts, *_ = self._run(
            [bad, self._plan("DONE")], lambda *a: None
        )
        self.assertEqual(outcome, "done")
        self.assertIn("受け付けられませんでした", [t for p, t in prompts if p == "p1"][1])

    def test_missing_reply_gets_one_reminder_and_mismatch_fails_at_once(self) -> None:
        plans = [
            self._plan("CONTINUE", [
                {"id": "a1", "to": "impl", "instructions": "x"},
                {"id": "q1", "to": "qa", "instructions": "y"},
            ]),
            self._plan("DONE"),
        ]
        calls = {"impl": 0, "qa": 0}

        def reply(role, nonce, text):
            calls[role] += 1
            if role == "impl":
                return None  # never writes
            return "wrong-nonce\nbody\n"

        outcome, run, saved, *_ = self._run(plans, reply)
        states = {t["id"]: (t["state"], t["error"]) for t in saved["tasks"]}
        self.assertEqual(states["a1"], ("failed", "返信がありません"))
        self.assertEqual(states["q1"], ("failed", "nonce が一致しません"))
        self.assertEqual(calls, {"impl": 2, "qa": 1})

    def test_stop_flag_holds_queued_tasks_and_skips_the_leader(self) -> None:
        plans = [
            self._plan("CONTINUE", [{"id": "a1", "to": "impl", "instructions": "x"}]),
            self._plan("DONE"),
        ]

        def reply(role, nonce, text):
            turns._TEAM_STOP.set()  # stop arrives while a1 runs
            return f"{nonce}\nok\n"

        outcome, run, saved, _, prompts, *_ = self._run(plans, reply)
        self.assertEqual(outcome, "stopped")
        self.assertEqual(saved["tasks"][0]["state"], "done")  # running task finished
        self.assertEqual(len([p for p, _ in prompts if p == "p1"]), 1)

    def test_queued_tasks_after_stop_become_held(self) -> None:
        plans = [
            self._plan("CONTINUE", [
                {"id": "a1", "to": "impl", "instructions": "x"},
                {"id": "a2", "to": "impl", "instructions": "y"},
            ]),
        ]

        def reply(role, nonce, text):
            turns._TEAM_STOP.set()
            return f"{nonce}\nok\n"

        outcome, run, saved, *_ = self._run(plans, reply)
        self.assertEqual([t["state"] for t in saved["tasks"]], ["done", "held"])

    # -- exclusivity and stop command ----------------------------------------
    def _alive(self, *pids):
        alive = set(pids)
        return mock.patch.object(turns, "_pid_runs_turns_runner", side_effect=lambda pid: pid in alive)

    def test_team_dialog_and_hub_exclude_each_other(self) -> None:
        member = turns.TeamMember(role="impl", pane_ref="x", title="t", mode="write", pane="w1:p2", name="impl")
        turns.register_dialog(["w1:p2"], {"pid": 11})
        with self._alive(11):
            with self.assertRaisesRegex(RuntimeError, "dialog"):
                turns.check_team_panes_free([member])
        turns.unregister_dialog(["w1:p2"], pid=11)
        turns._register_runner("teams", ["w1:p2"], {"pid": 22})
        with self._alive(22):
            with self.assertRaisesRegex(RuntimeError, "running team"):
                turns.check_team_panes_free([member])
            with self.assertRaisesRegex(RuntimeError, "member of a running team"):
                turns.check_dialog_panes_free([("w1:p2", "impl")])
            os.environ["HERDR_PANE_ID"] = "w1:p2"
            with tempfile.TemporaryDirectory() as notes:
                with self.assertRaisesRegex(RuntimeError, "member of a running team"):
                    turns.write_hub_pid(Path(notes), leader="boss")

    def test_team_stop_signals_live_runner_and_cleans_stale(self) -> None:
        turns._register_runner("teams", ["w1:p1", "w1:p3"], {"pid": 33, "panes": ["w1:p1", "w1:p3"], "timeout_min": 9})
        os.environ["HERDR_PANE_ID"] = "w1:p3"
        with self._alive(33), mock.patch.object(turns.os, "kill") as kill, \
                mock.patch.object(turns, "notify_herdr") as note:
            self.assertEqual(turns.run_turn_team(herdr="h", opts={"action": "stop"}), 0)
        kill.assert_called_once_with(33, turns.signal.SIGTERM)
        self.assertIn("最大 9 分", note.call_args.args[2])
        with self._alive(), mock.patch.object(turns.os, "kill") as kill, \
                mock.patch.object(turns, "herdr_run") as herdr_run, \
                mock.patch.object(turns, "notify_herdr"):
            self.assertEqual(turns.run_turn_team(herdr="h", opts={"action": "stop"}), 1)
        kill.assert_not_called()
        self.assertFalse(turns.team_registry_path("w1:p1").exists())
        self.assertEqual(sorted(c.args[1][2] for c in herdr_run.call_args_list), ["w1:p1", "w1:p3"])


def forum_reply(nonce: str, *blocks: dict[str, str], end: bool = True) -> str:
    """A member's outbox file: nonce, blocks (headers + body), REPLY_END."""
    lines = [nonce]
    for block in blocks:
        lines.append(turns.FORUM_POST_START)
        lines += [f"{key}: {value}" for key, value in block.items() if key != "body"]
        lines += ["---", block.get("body", "本文"), turns.FORUM_POST_END]
    if end:
        lines.append(turns.FORUM_REPLY_END)
    return "\n".join(lines) + "\n"


class TurnForumTests(unittest.TestCase):

    def test_topic_title_is_first_line_without_heading_marks(self) -> None:
        self.assertEqual(turns.forum_topic_title("\n# 議題：改良\n\n本文"), "議題：改良")
        self.assertEqual(turns.forum_topic_title("x" * 200, limit=10), "x" * 9 + "…")
        self.assertEqual(turns.forum_topic_title(""), "")
    def setUp(self) -> None:
        turns._FORUM_STOP.clear()
        self.addCleanup(turns._FORUM_STOP.clear)
        self._pane = os.environ.pop("HERDR_PANE_ID", None)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.object(turns.tempfile, "gettempdir", return_value=self._tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        os.environ.pop("HERDR_PANE_ID", None)
        if self._pane is not None:
            os.environ["HERDR_PANE_ID"] = self._pane

    # -- helpers ---------------------------------------------------------
    def _members(self, *names: str, **limits: dict[str, int]) -> list:
        members = []
        for index, name in enumerate(names, 1):
            member = turns.ForumMember(name=name, pane_ref=f"pane-{index}", role=f"{name} の役割")
            member.pane = f"w1:p{index}"
            member.label = f"pane-{index}"
            for key, value in limits.get(name, {}).items():
                setattr(member, key, value)
            members.append(member)
        return members

    def _forum(self, members, **kwargs):
        defaults = dict(
            herdr="h", members=members, topic="議題", run_dir=Path(self._tmp.name) / "run",
            poll_seconds=0.001, stable_seconds=0, idle_wait_ms=60_000, join_seconds=5,
        )
        defaults.update(kwargs)
        return turns.ForumRun(**defaults)

    def _run(self, members, responders, *, statuses=None, **kwargs):
        """Drive a forum. ``responders[name](note_text, nonce)`` → outbox text or None."""
        prompts: list[dict] = []
        by_pane = {m.pane: m.name for m in members}
        lock = __import__("threading").Lock()

        def fake_prompt(herdr, pane, text, *, timeout_ms, busy_timeout_ms=None, stop_event=None,
                        auto_yes=True, on_blocked=None, poll_seconds=1.0, env=None, strict_idle=False):
            with lock:
                prompts.append({"pane": pane, "text": text, "auto_yes": auto_yes, "stop": stop_event,
                                "strict_idle": strict_idle})
            meta = re.search(r"outbox=(\S+) nonce=(\S+)\]", text)
            note = re.search(r" note=(\S+) ", text)
            note_text = Path(note.group(1)).read_text(encoding="utf-8") if note else ""
            reply = responders[by_pane[pane]](note_text, meta.group(2))
            if reply is not None:
                Path(meta.group(1)).write_text(reply, encoding="utf-8")

        status_of = statuses or (lambda pane: "idle")
        forum = self._forum(members, **kwargs)
        with mock.patch.object(turns, "prompt_and_wait", side_effect=fake_prompt), \
                mock.patch.object(turns, "agent_status", side_effect=lambda h, pane, env=None: status_of(pane)), \
                mock.patch.object(turns, "herdr_json", side_effect=AssertionError("no direct herdr call")), \
                mock.patch.object(turns, "agent_read_text", side_effect=AssertionError("screen read")), \
                mock.patch.object(turns, "notify_herdr") as notify:
            outcome = forum.run()
        return forum, outcome, prompts, notify

    def test_forum_prompts_are_strict_idle(self) -> None:
        members = self._members("a", "b")

        def responder(note, nonce):
            return forum_reply(nonce, {"TO": "*", "KIND": "close", "body": "done"})

        _forum, _outcome, prompts, _notify = self._run(members, {"a": responder, "b": responder})
        self.assertTrue(prompts)
        self.assertTrue(all(p["strict_idle"] for p in prompts))

    def test_forum_not_sent_keeps_the_wake(self) -> None:
        members = self._members("a", "b")
        forum = self._forum(members)
        member = forum.members["a"]
        member.wakes = 1
        note = Path(self._tmp.name) / "note.md"
        outbox = Path(self._tmp.name) / "outbox.md"
        with mock.patch.object(turns, "prompt_and_wait", side_effect=turns.PromptNotSent("old server")), \
                mock.patch.object(turns, "notify_herdr"), \
                mock.patch.object(forum, "stall") as stall:
            forum.run_wake("a", "w1", None, note, outbox, "n", notices=["keep"])
        self.assertEqual(member.wakes, 0)
        self.assertIn("keep", member.notices)
        self.assertIn("--require-idle", stall.call_args[0][1])

    @staticmethod
    def _opening(note: str) -> bool:
        return "独立意見（ラウンド0）" in note.split("## 参加者", 1)[0]

    # -- pure parts ------------------------------------------------------
    def test_parse_forum_reply(self) -> None:
        self.assertEqual(turns.parse_forum_reply(None, "n")[0], "missing")
        self.assertEqual(turns.parse_forum_reply("  \n", "n")[0], "missing")
        self.assertEqual(turns.parse_forum_reply("xn\nREPLY_END\n", "n")[0], "mismatch")
        partial = forum_reply("n", {"TO": "*", "KIND": "open"}, end=False)
        self.assertEqual(turns.parse_forum_reply(partial, "n"), ("incomplete", []))
        text = forum_reply(
            "n",
            {"TO": "b", "KIND": "question", "body": "line1\n---\nline3"},
            {"TO": "*", "KIND": "pass", "body": ""},
        )
        status, blocks = turns.parse_forum_reply(text, "n")
        self.assertEqual(status, "ok")
        self.assertEqual([b["headers"]["KIND"] for b in blocks], ["question", "pass"])
        self.assertEqual(blocks[0]["body"], "line1\n---\nline3")
        self.assertEqual(blocks[0]["error"], "")
        broken = "n\n=== POST\nTO b\n---\nx\nPOST_END\n=== POST\nTO: *\nKIND: pass\n---\nPOST_END\nREPLY_END\n"
        status, blocks = turns.parse_forum_reply(broken, "n")
        self.assertIn("見出しの行を読めません", blocks[0]["error"])
        self.assertEqual(blocks[1]["error"], "")
        unclosed = "n\n=== POST\nTO: *\nKIND: open\n---\nbody\nREPLY_END\n"
        self.assertIn("POST_END がありません", turns.parse_forum_reply(unclosed, "n")[1][0]["error"])

    def test_post_start_lines_catch_merged_and_cut_posts(self) -> None:
        def parse(*lines):
            return turns.parse_forum_reply("\n".join(["n", *lines, "REPLY_END"]) + "\n", "n")[1]

        # POST_END missing: the block ends at the next === POST and is rejected
        # on its own instead of swallowing the next post.
        blocks = parse("=== POST", "TO: b", "KIND: question", "---", "Q",
                       "=== POST", "TO: *", "KIND: pass", "---", "POST_END")
        self.assertIn("POST_END がありません", blocks[0]["error"])
        self.assertEqual((blocks[1]["error"], blocks[1]["headers"]["KIND"]), ("", "pass"))
        # A POST_END line inside the body would cut the post: detected.
        blocks = parse("=== POST", "TO: b", "KIND: question", "---", "前半", "POST_END", "後半", "POST_END")
        self.assertIn("POST_END の後に行があります", blocks[0]["error"])
        # A missing === POST would merge two posts: detected.
        blocks = parse("=== POST", "TO: b", "KIND: question", "---", "Q", "POST_END",
                       "TO: *", "KIND: pass", "---", "POST_END")
        self.assertEqual(len(blocks), 1)
        self.assertIn("=== POST が抜けて", blocks[0]["error"])
        # Text before the first === POST is rejected; blank lines are fine.
        blocks = parse("TO: b", "=== POST", "KIND: close", "", "---", "POST_END", "")
        self.assertIn("より前に書かれた行", blocks[0]["error"])
        self.assertEqual(blocks[1]["error"], "")
        # In the forum, only the broken block is rejected.
        forum = self._discussion("a", "b", "c")
        text = "\n".join(["n", "=== POST", "TO: b", "KIND: question", "---", "Q",
                          "=== POST", "TO: c", "KIND: fact", "SOURCE: s", "---", "F", "POST_END", "REPLY_END"])
        outbox = forum.run_dir / "outbox" / "a" / "w001.md"
        self.assertEqual(forum.take_reply(forum.members["a"], "w001", *turns.parse_forum_reply(text, "n"), outbox), 1)
        self.assertEqual([p.kind for p in forum.posts], ["fact"])
        self.assertIn("POST_END がありません", forum.rejections[0]["reason"])

    def test_scheduler_is_pure_and_fair(self) -> None:
        def slot(name, **kw):
            base = dict(reachable=True, idle=True, in_flight=False, wakes_left=3, needs_work=True, priority=1)
            base.update(kw)
            return turns.ForumSlot(name=name, **base)

        slots = [
            slot("a"), slot("b", priority=2), slot("c", idle=False), slot("d", in_flight=True),
            slot("e", wakes_left=0), slot("f", needs_work=False), slot("g", reachable=False),
        ]
        self.assertEqual(turns.forum_schedule(slots, last_woken="", streak=0), ["b", "a"])
        # Woken twice in a row: skipped while someone else can be woken ...
        self.assertEqual(turns.forum_schedule(slots, last_woken="b", streak=2), ["a"])
        # ... but woken anyway when nobody else can (no deadlock).
        self.assertEqual(turns.forum_schedule([slot("b")], last_woken="b", streak=2), ["b"])

    def test_member_needs_work(self) -> None:
        needs = turns.forum_member_needs_work
        base = dict(opened=True, closed=False, posts_left=3, unread=0, unread_questions=0)
        self.assertTrue(needs(phase="opening", **{**base, "opened": False}))
        self.assertFalse(needs(phase="opening", **base))
        self.assertFalse(needs(phase="discussion", **base))
        self.assertTrue(needs(phase="discussion", **{**base, "unread": 1}))
        # Posts used up or closed: only a question addressed to the member.
        self.assertFalse(needs(phase="discussion", **{**base, "unread": 2, "posts_left": 0}))
        self.assertFalse(needs(phase="discussion", **{**base, "unread": 2, "closed": True}))
        self.assertTrue(needs(phase="discussion", **{**base, "posts_left": 0, "unread_questions": 1}))
        self.assertFalse(needs(phase="closing", **{**base, "unread": 1, "unread_questions": 1}))
        # ... or a rebuttal addressed to it by name.
        self.assertTrue(needs(phase="discussion", **{**base, "closed": True, "unread_rebuttals": 1}))
        self.assertTrue(needs(phase="discussion", **{**base, "posts_left": 0, "unread_rebuttals": 1}))
        self.assertFalse(needs(phase="closing", **{**base, "closed": True, "unread_rebuttals": 1}))

    def test_member_spec_roles_and_low_quota_wakes(self) -> None:
        self.assertEqual(
            turns.parse_forum_member_spec("pane-38=law:posts=3"),
            {"pane": "pane-38", "name": "law", "posts": 3},
        )
        for bad in ("pane-38", "pane-38=law:x=1", "pane-38=law:posts=0", "p=law:posts=a"):
            with self.assertRaises(RuntimeError):
                turns.parse_forum_member_spec(bad)
        members = turns.build_forum_members(
            [{"pane": "p1", "name": "law", "posts": 3}, {"pane": "p2", "name": "ops"},
             {"pane": "p3", "name": "dev", "posts": 7, "wakes": 4}],
            {"law": "法務"},
        )
        self.assertEqual([(m.max_posts, m.max_wakes) for m in members], [(3, 6), (8, 12), (7, 4)])
        self.assertEqual(members[0].role, "法務")
        with self.assertRaisesRegex(RuntimeError, "at least 2 members"):
            turns.build_forum_members([{"pane": "p1", "name": "a"}], {})
        seven = turns.build_forum_members(
            [{"pane": f"p{i}", "name": f"m{i}"} for i in range(1, 8)], {}
        )
        self.assertEqual(len(seven), 7)
        self.assertEqual(turns.forum_default_total_posts(2), 40)
        self.assertEqual(turns.forum_default_total_posts(4), 40)
        self.assertEqual(turns.forum_default_total_posts(7), 70)
        five = ["turn-forum", "start", "--topic", "t"] + [f"--member=p{i}=m{i}" for i in range(1, 6)]
        opts = turns.extract_turn_forum_argv(five)
        members, _ = turns._forum_options(opts)
        self.assertEqual((len(members), opts["max_posts"]), (5, 50))
        opts = turns.extract_turn_forum_argv(five + ["--max-posts", "12"])
        turns._forum_options(opts)
        self.assertEqual(opts["max_posts"], 12)
        opts = turns.extract_turn_forum_argv(five + ["--max-posts", "0"])
        with self.assertRaisesRegex(RuntimeError, "max-posts"):
            turns._forum_options(opts)
        with self.assertRaisesRegex(RuntimeError, "twice"):
            turns.build_forum_members([{"pane": "p1", "name": "a"}, {"pane": "p2", "name": "a"}], {})
        with self.assertRaisesRegex(RuntimeError, "non-member"):
            turns.build_forum_members([{"pane": "p1", "name": "a"}, {"pane": "p2", "name": "b"}], {"c": "x"})
        with self.assertRaisesRegex(RuntimeError, "lowercase"):
            turns.build_forum_members([{"pane": "p1", "name": "*"}, {"pane": "p2", "name": "b"}], {})

    def test_extract_argv(self) -> None:
        self.assertIsNone(turns.extract_turn_forum_argv(["turn-team"]))
        self.assertEqual(turns.extract_turn_forum_argv(["turn-forum", "stop"]), {"action": "stop"})
        opts = turns.extract_turn_forum_argv(
            ["turn-forum", "--member", "p1=a", "--member=p2=b:posts=3", "--topic", "t", "--minutes", "5"]
        )
        self.assertEqual(opts["member"], ["p1=a", "p2=b:posts=3"])
        self.assertEqual(opts["minutes"], 5.0)
        self.assertIsNone(opts["max_posts"])  # resolved from the roster size later
        self.assertFalse(opts["foreground"])
        with self.assertRaises(RuntimeError):
            turns.extract_turn_forum_argv(["turn-forum", "--bogus"])

    def test_role_file_is_delivered_only_to_its_member(self) -> None:
        path = Path(self._tmp.name) / "role = long.md"
        content = "詳細な役割\n独立した着眼点"
        path.write_text(content, encoding="utf-8")
        opts = turns.extract_turn_forum_argv(
            ["turn-forum", "--member=p1=a", "--member=p2=b", "--topic=t",
             "--role=a=summary", f"--role-file=a={path}"]
        )
        members, _ = turns._forum_options(opts)
        self.assertEqual(members[0].role_file, path.resolve())
        self.assertEqual(members[0].role_file_text, content)
        digest = turns.hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(members[0].role_file_sha256, digest)
        forum = self._forum(members)
        path.write_text("changed", encoding="utf-8")
        for name, expected in (("a", True), ("b", False)):
            note = forum.note_text(forum.members[name], "w001", 0, forum.run_dir / "o.md", "n")
            self.assertEqual(content in note, expected)
            self.assertEqual(digest in note, expected)
        self.assertNotIn(content, forum.roster_text())

    def test_role_file_rejects_bad_assignments_and_content(self) -> None:
        path = Path(self._tmp.name) / "role.md"
        path.write_text("role", encoding="utf-8")
        for specs in ([f"missing={path}"], ["a"], [f"a={path}", f"a={path}"],
                      [f"a={path.parent}"], [f"a={path.parent / 'missing'}"]):
            with self.subTest(specs=specs), self.assertRaises(RuntimeError):
                turns.load_forum_role_files(self._members("a", "b"), specs)
        for data in (b"", b"\xff", b"\0", b"x" * (turns.FORUM_ROLE_FILE_MAX_BYTES + 1),
                     b"-----BEGIN OPENSSH PRIVATE KEY-----"):
            with self.subTest(size=len(data)):
                path.write_bytes(data)
                with self.assertRaises(RuntimeError):
                    turns.load_forum_role_files(self._members("a", "b"), [f"a={path}"])

    def test_secret_patterns_are_narrow(self) -> None:
        self.assertEqual(turns.forum_secret_match("key sk-" + "a" * 40), "sk-api-key")
        self.assertEqual(turns.forum_secret_match("-----BEGIN OPENSSH PRIVATE KEY-----"), "pem-private-key")
        self.assertEqual(turns.forum_secret_match("AKIA" + "A" * 16), "aws-access-key-id")
        for harmless in ("password=を書かないこと", "sk-short", "ghp_short", "task-1234"):
            self.assertIsNone(turns.forum_secret_match(harmless), harmless)

    # -- accepting posts -------------------------------------------------
    def _discussion(self, *names, **limits):
        forum = self._forum(self._members(*names, **limits))
        forum.prepare()
        forum.phase = turns.FORUM_PHASE_DISCUSSION
        return forum

    def _take(self, forum, name, *blocks, wake="w001"):
        member = forum.members[name]
        outbox = forum.run_dir / "outbox" / name / f"{wake}.md"
        text = forum_reply("n", *blocks)
        outbox.write_text(text, encoding="utf-8")
        status, parsed = turns.parse_forum_reply(text, "n")
        return forum.take_reply(member, wake, status, parsed, outbox)

    def test_partial_accept_rejects_off_roster_block_only(self) -> None:
        forum = self._discussion("a", "b", "c")
        accepted = self._take(
            forum, "a",
            {"TO": "b", "KIND": "question", "body": "Q1"},
            {"TO": "pane-99", "KIND": "question", "body": "外へ"},
            {"TO": "pane-3", "KIND": "fact", "SOURCE": "unverified", "body": "F"},
        )
        self.assertEqual(accepted, 2)
        self.assertEqual([(p.seq, p.to, p.kind) for p in forum.posts], [(1, "b", "question"), (2, "c", "fact")])
        self.assertEqual(len(forum.rejections), 1)
        self.assertEqual(forum.rejections[0]["block"], 2)
        self.assertIn("参加者の名前か *", forum.members["a"].notices[0])
        board = [json.loads(line) for line in (forum.run_dir / "board.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["seq"] for r in board], [1, 2])
        self.assertTrue((forum.run_dir / "posts" / "0002.md").exists())
        self.assertIn("Q1", (forum.run_dir / "transcript.md").read_text(encoding="utf-8"))

    def test_rejections_carry_a_code_without_the_input(self) -> None:
        forum = self._discussion("a", "b", "c")
        self._take(forum, "b", {"TO": "*", "KIND": "question", "body": "全員に聞く"})
        self._take(forum, "a", {"TO": "zz-secret-name", "KIND": "agree", "IN_REPLY_TO": "1", "body": "x"},
                   wake="w002")
        self.assertEqual([r["code"] for r in forum.rejections], ["star-question", "to-invalid"])
        log = (forum.run_dir / "forum.log").read_text(encoding="utf-8")
        self.assertIn("event=rejected block=1 code=star-question", log)
        self.assertIn("code=to-invalid", log)
        forum.save()
        saved = json.loads((forum.run_dir / "forum.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["rejections"], 2)
        self.assertEqual(
            saved["rejection_details"],
            [{"member": "b", "wake": "w001", "block": 1, "code": "star-question"},
             {"member": "a", "wake": "w002", "block": 1, "code": "to-invalid"}],
        )
        self.assertNotIn("zz-secret-name", json.dumps(saved, ensure_ascii=False))
        forum.write_result()
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("b w001 の 1 通目: 全員宛て（*）の質問（star-question）", result)
        self.assertNotIn("zz-secret-name", result)
        self.assertTrue(all(code in turns.FORUM_REJECT_LABELS for code in ("other", "opening-only")))

    def test_opening_accepts_sourced_fact_with_open(self) -> None:
        forum = self._forum(self._members("a", "b"))
        forum.prepare()
        note = forum.note_text(forum.members["a"], "w001", 0, forum.run_dir / "o.md", "n")
        self.assertIn("確かめた事実だけ", note)
        self.assertIn("KIND: fact（TO: *、SOURCE に出典）", note)
        self.assertIn("SOURCE: unverified は受理しません", note)
        self.assertNotIn("確かめた事実や出典は open の本文に書いてください", note)
        self.assertNotIn("posts/", note)
        # fact を先に書いても、同じ起床の open を先に受理するので fact も通る。
        accepted = self._take(
            forum, "a",
            {"TO": "*", "KIND": "fact", "SOURCE": "https://example.org", "body": "F"},
            {"TO": "*", "KIND": "open", "body": "意見"},
        )
        self.assertEqual(accepted, 2)
        self.assertEqual([p.kind for p in forum.posts], ["open", "fact"])
        self.assertEqual(forum.posts[1].source, "https://example.org")
        self.assertEqual(forum.posts[1].to, "*")
        self.assertTrue(forum.members["a"].opened)
        self.assertEqual(forum.rejections, [])
        self.assertTrue(all(code in turns.FORUM_REJECT_LABELS for code in (
            "opening-only", "opening-fact", "opening-fact-to", "opening-fact-reply",
            "opening-fact-unverified",
        )))

    def test_opening_fact_without_source_is_still_rejected(self) -> None:
        forum = self._forum(self._members("a", "b"))
        forum.prepare()
        self._take(
            forum, "a",
            {"TO": "*", "KIND": "open", "body": "意見"},
            {"TO": "*", "KIND": "fact", "body": "出典なし"},
        )
        self.assertEqual([p.kind for p in forum.posts], ["open"])
        self.assertEqual([r["code"] for r in forum.rejections], ["source-missing"])

    def test_opening_fact_unverified_is_rejected(self) -> None:
        forum = self._forum(self._members("a", "b"))
        forum.prepare()
        self._take(
            forum, "a",
            {"TO": "*", "KIND": "open", "body": "意見"},
            {"TO": "*", "KIND": "fact", "SOURCE": "unverified", "body": "未確認"},
        )
        self.assertEqual([p.kind for p in forum.posts], ["open"])
        self.assertEqual([r["code"] for r in forum.rejections], ["opening-fact-unverified"])
        self.assertEqual(forum.rejections[0]["block"], 2)
        # 大文字小文字は区別しない。
        self._take(
            forum, "b",
            {"TO": "*", "KIND": "pass", "body": ""},
            {"TO": "*", "KIND": "fact", "SOURCE": "Unverified", "body": "未確認"},
            wake="w002",
        )
        self.assertEqual([p.kind for p in forum.posts], ["open", "pass"])
        self.assertEqual(
            [r["code"] for r in forum.rejections],
            ["opening-fact-unverified", "opening-fact-unverified"],
        )
        forum.write_result()
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("独立意見の段階の fact の SOURCE が unverified（opening-fact-unverified）", result)

    def test_discussion_still_accepts_unverified_fact(self) -> None:
        forum = self._discussion("a", "b")
        self.assertEqual(
            self._take(forum, "a", {"TO": "*", "KIND": "fact", "SOURCE": "unverified", "body": "F"}),
            1,
        )
        self.assertEqual(forum.posts[0].source, "unverified")
        self.assertEqual(forum.rejections, [])

    def test_opening_fact_addressed_to_others_is_rejected(self) -> None:
        forum = self._forum(self._members("a", "b"))
        forum.prepare()
        self._take(
            forum, "a",
            {"TO": "*", "KIND": "open", "body": "意見"},
            {"TO": "b", "KIND": "fact", "SOURCE": "https://example.org", "body": "他人宛て"},
        )
        self.assertEqual([p.kind for p in forum.posts], ["open"])
        self.assertEqual([r["code"] for r in forum.rejections], ["opening-fact-to"])
        self.assertEqual(forum.rejections[0]["block"], 2)

    def test_opening_fact_alone_does_not_finish_round_zero(self) -> None:
        forum = self._forum(self._members("a", "b"))
        forum.prepare()
        self.assertEqual(
            self._take(forum, "a", {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F"}),
            0,
        )
        self.assertEqual(forum.posts, [])
        self.assertFalse(forum.members["a"].opened)
        self.assertEqual([r["code"] for r in forum.rejections], ["opening-fact"])
        # pass と一緒なら受理し、独立意見は終わる。
        self.assertEqual(
            self._take(
                forum, "a",
                {"KIND": "pass", "body": ""},
                {"KIND": "fact", "SOURCE": "s", "body": "F"},
                wake="w002",
            ),
            2,
        )
        self.assertEqual([p.kind for p in forum.posts], ["pass", "fact"])
        self.assertTrue(forum.members["a"].opened)

    def test_opening_fact_with_reply_to_is_rejected(self) -> None:
        forum = self._forum(self._members("a", "b"))
        forum.prepare()
        self._take(forum, "b", {"TO": "*", "KIND": "open", "body": "B"})
        self._take(
            forum, "a",
            {"TO": "*", "KIND": "open", "body": "意見"},
            {"TO": "*", "KIND": "fact", "SOURCE": "s", "IN_REPLY_TO": "1", "body": "参照"},
        )
        self.assertEqual([p.kind for p in forum.posts], ["open", "open"])
        self.assertEqual([r["code"] for r in forum.rejections], ["opening-fact-reply"])

    def test_opening_still_rejects_question(self) -> None:
        forum = self._forum(self._members("a", "b"))
        forum.prepare()
        self._take(
            forum, "a",
            {"TO": "*", "KIND": "open", "body": "意見"},
            {"TO": "b", "KIND": "question", "body": "Q"},
        )
        self.assertEqual([p.kind for p in forum.posts], ["open"])
        self.assertEqual([r["code"] for r in forum.rejections], ["opening-only"])

    def test_opening_fact_appears_in_result_facts(self) -> None:
        forum = self._forum(self._members("a", "b"))
        forum.prepare()
        self._take(
            forum, "a",
            {"TO": "*", "KIND": "open", "body": "意見"},
            {"TO": "*", "KIND": "fact", "SOURCE": "労働基準法第32条", "body": "週40時間"},
        )
        self._take(forum, "b", {"TO": "*", "KIND": "pass", "body": ""}, wake="w002")
        forum.advance_phase()
        self.assertEqual(forum.phase, turns.FORUM_PHASE_DISCUSSION)
        # 独立意見の fact は、議論の配達で全員宛てとして見える。
        unread = forum.unread_for("b")
        self.assertEqual([(p.kind, p.sender) for p in unread], [("open", "a"), ("fact", "a")])
        forum.outcome = "quiet"
        forum.write_result()
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        facts = result.split("## 事実の一覧", 1)[1].split("##", 1)[0]
        self.assertIn("#2（a） 週40時間（出典: 労働基準法第32条）", facts)
        data = json.loads((forum.run_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual([f["seq"] for f in data["facts"]], [2])
        self.assertEqual(data["version"], 1)

    def test_note_lists_own_accepted_posts(self) -> None:
        forum = self._discussion("a", "b")
        self._take(forum, "a", {"TO": "b", "KIND": "question", "body": "Q"})
        self._take(forum, "b", {"TO": "a", "KIND": "answer", "IN_REPLY_TO": "1", "body": "A"})
        self._take(forum, "a", {"TO": "*", "KIND": "fact", "SOURCE": "unverified", "body": "F"}, wake="w003")
        note = forum.note_text(forum.members["a"], "w004", len(forum.posts), forum.run_dir / "o.md", "n")
        own = note.split("## あなたの投稿", 1)[1].split("##", 1)[0]
        self.assertIn("- #1 [question] → b", own)
        self.assertIn("- #3 [fact] → *", own)
        self.assertNotIn("#2", own)

    def test_result_shows_stop_reason_and_unseen_rebuttals(self) -> None:
        forum = self._discussion("a", "b", "c", c={"max_posts": 1})
        self._take(forum, "a", {"TO": "b", "KIND": "question", "body": "Q"})
        self._take(forum, "c", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R"})
        self._take(forum, "a", {"KIND": "close", "body": ""}, wake="w003")
        self._take(forum, "b", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R2"}, wake="w004")
        forum.members["a"].cursor = 2  # a read up to #2, then closed; #4 never reached it
        forum.write_result()
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("| 停止理由 |", result)
        self.assertRegex(result, r"\| a \|.*\| close \|")
        self.assertRegex(result, r"\| c \|.*\| 発言の上限 \|")
        unseen = result.split("## 本人に届かなかった名指しの反論", 1)[1].split("##", 1)[0]
        self.assertIn("#4（b）→ a（← #1）: a の停止理由は close", unseen)
        self.assertNotIn("#2（c）", unseen)

    def test_result_json_matches_result_md_without_bodies(self) -> None:
        forum = self._discussion("a", "b", "c", c={"max_posts": 1})
        self._take(forum, "a", {"TO": "b", "KIND": "question", "body": "本文Q-秘密"})
        self._take(forum, "c", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "本文R"})
        self._take(forum, "a", {"KIND": "close", "body": ""}, wake="w003")
        self._take(forum, "b", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R2"}, wake="w004")
        self._take(forum, "b", {"TO": "*", "KIND": "question", "body": "全員に聞く"}, wake="w005")
        forum.members["a"].cursor = 2
        forum.write_result()
        md = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        self.assertTrue(md.startswith("<!-- herdr-turns/forum-result version=1 -->\n# 協議の結果"))
        self.assertIn("result.json", md)
        data = json.loads((forum.run_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual((data["format"], data["version"]), ("herdr-turns/forum-result", 1))
        legacy = forum.result_data()

        def seqs(lines):
            return [int(re.match(r"#(\d+)（", line).group(1)) for line in lines]

        self.assertEqual([d["target"] for d in data["disputes"]], seqs(legacy["disputes"]))
        self.assertEqual([u["seq"] for u in data["unanswered"]], seqs(legacy["unanswered"]))
        self.assertEqual([a["seq"] for a in data["agreements"]], seqs(legacy["agreements"]))
        self.assertEqual([f["seq"] for f in data["facts"]], seqs(legacy["facts"]))
        self.assertNotIn(forum.topic, json.dumps(data, ensure_ascii=False))
        self.assertEqual([u["seq"] for u in data["unseen_rebuttals"]], [4])
        self.assertEqual(data["unseen_rebuttals"][0]["stop_reason"], "close")
        self.assertEqual(len(data["unseen_rebuttals"]), len(forum.unseen_rebuttals()))
        self.assertEqual([r["code"] for r in data["rejections"]], ["star-question"])
        self.assertEqual({m["name"]: m["stop_reason"] for m in data["members"]}["c"], "発言の上限")
        text = json.dumps(data, ensure_ascii=False)
        for body in ("本文Q-秘密", "本文R", "全員に聞く", "の役割"):
            self.assertNotIn(body, text)

    def test_block_rules(self) -> None:
        forum = self._discussion("a", "b", "c")
        self._take(forum, "b", {"TO": "a", "KIND": "question", "body": "Q"})
        cases = [
            ({"TO": "b", "KIND": "answer", "body": "x"}, "IN_REPLY_TO"),
            ({"TO": "b", "KIND": "answer", "IN_REPLY_TO": "9", "body": "x"}, "#9 はありません"),
            ({"TO": "b", "KIND": "fact", "body": "x"}, "SOURCE"),
            ({"TO": "a", "KIND": "question", "body": "x"}, "自分宛て"),
            ({"TO": "*", "KIND": "open", "body": "x"}, "独立意見の段階だけ"),
            ({"TO": "b", "KIND": "shout", "body": "x"}, "KIND は"),
            ({"FROM": "b", "TO": "b", "KIND": "agree", "IN_REPLY_TO": "1", "body": "x"}, "FROM"),
            ({"TO": "b", "KIND": "agree", "IN_REPLY_TO": "1", "body": ""}, "本文がありません"),
            ({"TO": "b", "KIND": "answer", "IN_REPLY_TO": "1", "body": "x" * 8001}, "8000 文字"),
        ]
        for block, reason in cases:
            with self.subTest(reason=reason):
                forum.rejections.clear()
                self.assertEqual(self._take(forum, "a", block), 0)
                self.assertIn(reason, forum.rejections[0]["reason"])
        # FROM may name the member by pane label; pass/close need no TO.
        self.assertEqual(
            self._take(forum, "a",
                       {"FROM": "pane-1", "TO": "b", "KIND": "answer", "IN_REPLY_TO": "#1", "body": "A"},
                       {"KIND": "close", "body": ""}),
            2,
        )
        self.assertTrue(forum.members["a"].closed)
        self.assertEqual(forum.members["a"].posts, 1)  # close is not counted

    def test_per_wake_and_question_limits(self) -> None:
        forum = self._discussion("a", "b", "c")
        q = {"TO": "b", "KIND": "question", "body": "Q"}
        # Three accepted per wake; the second open question is the last allowed.
        accepted = self._take(forum, "a", q, q, {"TO": "c", "KIND": "fact", "SOURCE": "s", "body": "F"},
                              {"TO": "c", "KIND": "fact", "SOURCE": "s", "body": "F2"})
        self.assertEqual(accepted, 3)
        self.assertIn("3 通まで", forum.rejections[-1]["reason"])
        self.assertEqual(self._take(forum, "a", q, wake="w002"), 0)
        self.assertIn("答えを待っている質問が 2 件", forum.rejections[-1]["reason"])
        # Answer both; a third question to b is fine, a fourth in a row is not.
        self._take(forum, "b", {"TO": "a", "KIND": "answer", "IN_REPLY_TO": "1", "body": "A"},
                   {"TO": "a", "KIND": "answer", "IN_REPLY_TO": "2", "body": "A"})
        forum.members["a"].recent = [("question", "b")] * 3
        self.assertEqual(self._take(forum, "a", q, wake="w003"), 0)
        self.assertIn("3 回続けて", forum.rejections[-1]["reason"])

    def test_post_star_and_total_limits(self) -> None:
        forum = self._discussion("a", "b", "c", a={"max_posts": 1})
        forum.star_per_member = 3
        fact = {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F"}
        self.assertEqual(self._take(forum, "a", fact), 1)
        self.assertEqual(self._take(forum, "a", fact, {"KIND": "pass", "body": ""}, wake="w002"), 1)
        self.assertIn("あなた宛ての質問への answer、あなた宛ての rebuttal への応答", forum.rejections[-1]["reason"])
        self.assertEqual(self._take(forum, "b", fact, fact, fact), 3)
        self.assertEqual(self._take(forum, "b", fact, wake="w002"), 0)
        self.assertIn("全員宛て（*）の上限（3）", forum.rejections[-1]["reason"])
        forum.total_posts = forum.counted_total()
        self.assertEqual(self._take(forum, "c", {"TO": "a", "KIND": "fact", "SOURCE": "s", "body": "F"}), 0)
        self.assertIn("全体の発言数の上限", forum.rejections[-1]["reason"])

    def test_question_to_member_who_cannot_answer_is_noted(self) -> None:
        forum = self._discussion("a", "b", "c", b={"max_wakes": 1, "wakes": 1})
        self._take(forum, "a", {"TO": "b", "KIND": "question", "body": "Q"})
        self.assertIn("起床回数の上限", forum.members["a"].notices[-1])
        forum.outcome = "quiet"
        forum.write_result()
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("#1（a） → b: Q（起床回数の上限に達している）", result)

    def test_secret_block_is_rejected_and_never_recorded(self) -> None:
        forum = self._discussion("a", "b", "c")
        secret = "sk-" + "Z" * 40
        accepted = self._take(
            forum, "a",
            {"TO": "b", "KIND": "fact", "SOURCE": "s", "body": f"鍵は {secret}"},
            {"TO": "b", "KIND": "fact", "SOURCE": "s", "body": "password= を書かない"},
        )
        self.assertEqual(accepted, 1)
        self.assertEqual(forum.secret_hits[0]["pattern"], "sk-api-key")
        forum.outcome = "quiet"
        forum.write_result()
        forum.save()
        for name in ("RESULT.md", "forum.json", "forum.log", "board.jsonl", "transcript.md"):
            self.assertNotIn(secret, (forum.run_dir / name).read_text(encoding="utf-8"), name)
        self.assertNotIn(secret, " ".join(forum.members["a"].notices))
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("sk-api-key", result)
        self.assertIn(str(forum.run_dir / "outbox" / "a" / "w001.md"), result)
        data = json.loads((forum.run_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(
            data["secret_rejections"], [{"member": "a", "wake": "w001", "block": 1, "pattern": "sk-api-key"}]
        )
        self.assertNotIn(secret, json.dumps(data, ensure_ascii=False))
        self.assertNotIn("鍵は", json.dumps(data, ensure_ascii=False))
        # The outbox keeps the value for the moderator to check; nothing deletes it.
        self.assertIn(secret, (forum.run_dir / "outbox" / "a" / "w001.md").read_text(encoding="utf-8"))

    def test_result_lists_agreements_disputes_and_facts(self) -> None:
        forum = self._discussion("a", "b", "c")
        self._take(forum, "a", {"TO": "*", "KIND": "fact", "SOURCE": "unverified", "body": "F1"})
        self._take(forum, "b", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R"})
        self._take(forum, "c", {"TO": "a", "KIND": "agree", "IN_REPLY_TO": "1", "body": "ok"})
        forum.outcome = "quiet"
        forum.write_result()
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("#1（a） [fact] F1 ← 同意: c", result)
        self.assertIn("#1（a） に #2（b） が反論（形式上の解消記録なし）", result)
        self.assertIn("当事者それぞれの最後の投稿: a #1, b #2", result)
        self.assertIn("F1（未確認） ※異論: #2", result)
        self.assertIn("空欄。進行役が書く", result)
        self.assertIn("進行役が書く", (forum.run_dir / "draft.md").read_text(encoding="utf-8"))

    def test_note_remaining_mentions_over_limit_answer(self) -> None:
        forum = self._discussion("a", "b")
        note = forum.note_text(forum.members["a"], "w001", 0, forum.run_dir / "o.md", "n")
        remaining = note.split("## 残り", 1)[1].split("##", 1)[0]
        self.assertIn(
            "個人の発言上限の後も、自分宛ての question への answer は受理される"
            "（全体の上限・起床の上限・終了条件は別に効く）",
            remaining,
        )
        self.assertNotIn("必ず回答できる", remaining)

    def test_result_formal_disputes_last_posts_and_close_pass_agrees(self) -> None:
        forum = self._discussion("a", "b", "c")
        self._take(forum, "a", {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "A"})
        self._take(forum, "b", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R"})
        self._take(forum, "a", {"KIND": "close", "body": "議論を終える"})
        self._take(forum, "c", {"TO": "a", "KIND": "agree", "IN_REPLY_TO": "3", "body": "受け取る"})
        self._take(forum, "b", {"TO": "a", "KIND": "agree", "IN_REPLY_TO": "1", "body": "別件に同意"})
        self._take(forum, "b", {"KIND": "pass", "body": "保留"}, wake="w002")
        self._take(forum, "c", {"TO": "b", "KIND": "agree", "IN_REPLY_TO": "6", "body": "保留を受け取る"}, wake="w003")
        # 本文で受け入れても、rebuttal 自体への agree が無ければ形式判定は残す。
        self._take(forum, "a", {"TO": "b", "KIND": "fact", "SOURCE": "s", "body": "受け入れる"}, wake="w004")
        forum.outcome = "quiet"
        forum.write_result()
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        agreements = result.split("## 合意点", 1)[1].split("##", 1)[0]
        close_pass = result.split("## 終了・保留への応答", 1)[1].split("##", 1)[0]
        disputes = result.split("## 形式上の解消記録が無い rebuttal", 1)[1].split("##", 1)[0]
        self.assertNotIn("[close]", agreements)
        self.assertNotIn("[pass]", agreements)
        self.assertIn("#1（a） [fact]", agreements)
        self.assertIn("#3（a） [close]", close_pass)
        self.assertIn("同意: c", close_pass)
        self.assertIn("#6（b） [pass]", close_pass)
        self.assertIn("同意: c", close_pass)
        self.assertIn("反論された側がその rebuttal に agree したときだけ解消とみなす形式判定", disputes)
        self.assertIn("撤回や受け入れを本文で書いた投稿は、進行役が読んで判断する", disputes)
        self.assertIn("#1（a） に #2（b） が反論（形式上の解消記録なし）", disputes)
        # 当事者 a の最後は #8、b の最後は #6。混ぜた末尾2件（#6, #8）ではない。
        self.assertIn("当事者それぞれの最後の投稿: a #8, b #6", disputes)
        self.assertNotIn("双方の最後の投稿", disputes)
        self.assertNotIn("#6, #8", disputes)

    # -- the loop ----------------------------------------------------------
    def test_full_forum_round_zero_then_addressed_discussion(self) -> None:
        def a(note, nonce):
            if self._opening(note):
                return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "A の意見"})
            if "b → * [answer" in note:
                return forum_reply(nonce, {"KIND": "close", "body": ""})
            if "a → b [question" not in note:
                return forum_reply(nonce, {"TO": "b", "KIND": "question", "body": "根拠は？"})
            return forum_reply(nonce, {"KIND": "pass", "body": ""})

        def b(note, nonce):
            if self._opening(note):
                return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "B の意見"})
            found = re.search(r"#(\d+) a → b \[question", note)
            if found and "まだ答えのない質問\n\n- #" in note:
                # Answered to everyone, so c is woken to read it too.
                return forum_reply(nonce, {"TO": "*", "KIND": "answer", "IN_REPLY_TO": found.group(1), "body": "第32条"})
            return forum_reply(nonce, {"KIND": "pass", "body": ""})

        def c(note, nonce):
            if self._opening(note):
                # Round 0: no other opinion is shown.
                assert "posts/" not in note, note
                return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "C の意見"})
            found = re.search(r"#(\d+) b → \* \[answer", note)
            if found:
                return forum_reply(nonce, {"TO": "b", "KIND": "agree", "IN_REPLY_TO": found.group(1), "body": "同意"},
                                   {"KIND": "close", "body": ""})
            return forum_reply(nonce, {"KIND": "pass", "body": ""})

        members = self._members("a", "b", "c")
        forum, outcome, prompts, notify = self._run(members, {"a": a, "b": b, "c": c})
        self.assertIn(outcome, {"quiet", "all-closed"})
        # Only roster panes, never with auto-yes, always with the forum stop flag.
        self.assertTrue({p["pane"] for p in prompts} <= {"w1:p1", "w1:p2", "w1:p3"})
        self.assertTrue(all(p["auto_yes"] is False and p["stop"] is turns._FORUM_STOP for p in prompts))
        self.assertEqual(sorted(p["pane"] for p in prompts[:3]), ["w1:p1", "w1:p2", "w1:p3"])
        kinds = [p.kind for p in forum.posts]
        self.assertEqual(sorted(kinds[:3]), ["open", "open", "open"])
        for kind in ("question", "answer", "agree"):
            self.assertIn(kind, kinds)
        self.assertEqual([p.seq for p in forum.posts], list(range(1, len(forum.posts) + 1)))
        data = json.loads((forum.run_dir / "forum.json").read_text(encoding="utf-8"))
        self.assertEqual(data["outcome"], outcome)
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("← 同意: c", result)
        self.assertIn("## 未回答の質問\n\n（なし）", result)
        # A delivery names posts by path; it never pastes another member's text.
        self.assertFalse(any("第32条" in p["text"] for p in prompts))

    def test_busy_member_is_never_prompted_and_others_go_on(self) -> None:
        def opener(note, nonce):
            if self._opening(note):
                return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "意見"})
            return forum_reply(nonce, {"KIND": "pass", "body": ""})

        members = self._members("a", "b", "c")
        forum, outcome, prompts, _ = self._run(
            members, {"a": opener, "b": opener, "c": opener},
            statuses=lambda pane: "working" if pane == "w1:p2" else "idle",
            idle_wait_ms=20,
        )
        self.assertNotIn("w1:p2", {p["pane"] for p in prompts})
        self.assertEqual(forum.members["b"].state, "absent")
        self.assertEqual(forum.members["b"].stalls, 2)
        self.assertEqual(forum.members["b"].wakes, 0)
        self.assertEqual(outcome, "quiet")
        self.assertTrue(forum.members["a"].opened and forum.members["c"].opened)
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("- b: なし", result)

    def test_blocked_member_is_reported_by_name_only(self) -> None:
        members = self._members("a", "b")
        forum, outcome, prompts, notify = self._run(
            members, {"a": lambda n, x: forum_reply(x, {"KIND": "pass", "body": ""}),
                      "b": lambda n, x: forum_reply(x, {"KIND": "pass", "body": ""})},
            statuses=lambda pane: "blocked" if pane == "w1:p2" else "idle",
            idle_wait_ms=20,
        )
        titles = [c.args[1] for c in notify.call_args_list]
        self.assertIn("協議: pane-2 が確認待ち", titles)
        self.assertTrue(all(c.args[2] is None for c in notify.call_args_list if "確認待ち" in c.args[1]))

    def test_silent_member_gets_one_reminder_per_wake_then_absent(self) -> None:
        members = self._members("a", "b")
        forum, outcome, prompts, _ = self._run(
            members,
            {"a": lambda n, x: forum_reply(x, {"KIND": "pass", "body": ""}), "b": lambda n, x: None},
        )
        to_b = [p["text"] for p in prompts if p["pane"] == "w1:p2"]
        self.assertEqual(len(to_b), 4)  # (wake + reminder) × 2 stalls
        self.assertEqual(sum("reminder" in t for t in to_b), 2)
        self.assertEqual(forum.members["b"].state, "absent")
        self.assertEqual(forum.members["b"].wakes, 4)

    def test_wake_limit_is_never_exceeded(self) -> None:
        members = self._members("a", "b", "c", c={"max_wakes": 1})

        def chatty(note, nonce):
            if self._opening(note):
                return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "意見"})
            return forum_reply(nonce, {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "また"})

        forum, outcome, prompts, _ = self._run(members, {"a": chatty, "b": chatty, "c": chatty})
        self.assertEqual(sum(p["pane"] == "w1:p3" for p in prompts), 1)
        for m in forum.members.values():
            self.assertLessEqual(m.wakes, m.max_wakes)
            self.assertLessEqual(m.star_posts, forum.star_per_member)

    def test_stop_ends_waits_and_stops_delivery(self) -> None:
        def stopper(note, nonce):
            turns._FORUM_STOP.set()
            return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "意見"})

        members = self._members("a", "b")
        forum, outcome, prompts, _ = self._run(members, {"a": stopper, "b": stopper})
        self.assertEqual(outcome, "stopped")
        self.assertLessEqual(len(prompts), 2)
        self.assertTrue((forum.run_dir / "RESULT.md").exists())

    def test_time_limit_ends_the_forum(self) -> None:
        members = self._members("a", "b")
        forum, outcome, prompts, _ = self._run(
            members, {"a": lambda n, x: None, "b": lambda n, x: None},
            statuses=lambda pane: "working", minutes=0.0005,
        )
        self.assertEqual(outcome, "time")
        self.assertEqual(prompts, [])

    # -- prompt_and_wait options -------------------------------------------
    def test_prompt_and_wait_forum_options(self) -> None:
        stop = __import__("threading").Event()
        stop.set()
        with mock.patch.object(turns, "herdr_json") as hj, \
                mock.patch.object(turns, "agent_status", return_value="idle"):
            with self.assertRaises(turns.HubStopRequested):
                turns.prompt_and_wait("h", "a", "x", timeout_ms=1000, stop_event=stop)
        hj.assert_not_called()
        self.assertFalse(turns._HUB_STOP.is_set())
        # A busy target past busy_timeout_ms: nothing is sent; blocked is reported once.
        seen = []
        with mock.patch.object(turns, "herdr_json") as hj, \
                mock.patch.object(turns, "agent_status", return_value="blocked"), \
                mock.patch.object(turns.time, "sleep"):
            with self.assertRaises(turns.TargetBusyTimeout):
                turns.prompt_and_wait("h", "a", "x", timeout_ms=60_000, busy_timeout_ms=0,
                                      poll_seconds=0, on_blocked=lambda: seen.append(1))
        hj.assert_not_called()
        self.assertEqual(seen, [1])
        # auto_yes=False never answers a permission dialog after the submit.
        statuses = iter(["idle", "idle", "blocked", "idle"])
        with mock.patch.object(turns, "prepare_agent"), mock.patch.object(turns, "herdr_json"), \
                mock.patch.object(turns, "agent_status", side_effect=lambda *a, **k: next(statuses)), \
                mock.patch.object(turns, "try_auto_yes_for_target") as yes, \
                mock.patch.object(turns.time, "sleep"):
            turns.prompt_and_wait("h", "a", "x", timeout_ms=5000, poll_seconds=0, auto_yes=False)
        yes.assert_not_called()

    # -- registry, CLI -------------------------------------------------------
    def _alive(self, *pids):
        alive = set(pids)
        return mock.patch.object(turns, "_pid_runs_turns_runner", side_effect=lambda pid: pid in alive)

    def test_forum_dialog_team_and_hub_exclude_each_other(self) -> None:
        turns._register_runner("forums", ["w1:p2", "w1:p9"], {"pid": 55})
        with self._alive(55):
            with self.assertRaisesRegex(RuntimeError, "running forum"):
                turns.check_dialog_panes_free([("w1:p2", "rev")])
            with self.assertRaisesRegex(RuntimeError, "already taking part in a forum"):
                turns.check_forum_panes_free([("w1:p9", "mod")])
            os.environ["HERDR_PANE_ID"] = "w1:p2"
            with tempfile.TemporaryDirectory() as notes:
                with self.assertRaisesRegex(RuntimeError, "running forum"):
                    turns.write_hub_pid(Path(notes), leader="boss")
        turns.register_dialog(["w1:p3"], {"pid": 66})
        with self._alive(66):
            with self.assertRaisesRegex(RuntimeError, "dialog"):
                turns.check_forum_panes_free([("w1:p3", "x")])

    def test_stop_signals_live_forum_and_cleans_stale(self) -> None:
        turns._register_runner("forums", ["w1:p1", "w1:p2"], {"pid": 4242, "panes": ["w1:p1", "w1:p2"]})
        os.environ["HERDR_PANE_ID"] = "w1:p2"
        with self._alive(4242), mock.patch.object(turns.os, "kill") as kill, \
                mock.patch.object(turns, "notify_herdr"):
            self.assertEqual(turns.run_turn_forum(herdr="h", opts={"action": "stop"}), 0)
        kill.assert_called_once_with(4242, turns.signal.SIGTERM)
        with self._alive(), mock.patch.object(turns.os, "kill") as kill, \
                mock.patch.object(turns, "notify_herdr"):
            self.assertEqual(turns.run_turn_forum_stop(herdr="h"), 1)
        kill.assert_not_called()
        self.assertFalse(turns.forum_registry_path("w1:p1").exists())

    def _cli(self, argv, panes, agents):
        def fake(herdr, args, env=None):
            if args[:2] == ["pane", "list"]:
                return {"result": {"panes": panes}}
            if args[:2] == ["agent", "list"]:
                return {"result": {"agents": agents}}
            raise AssertionError(args)

        out = io.StringIO()
        with mock.patch.object(turns, "herdr_json", side_effect=fake), \
                mock.patch.object(turns, "notify_herdr") as notify, \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = turns.main(argv)
        return code, out.getvalue(), notify

    def test_dry_run_fixes_pane_ids_and_refuses_moderator(self) -> None:
        os.environ["HERDR_PANE_ID"] = "w1:p1"
        panes = [{"pane_id": f"w1:p{i}", "label": f"pane-{i}"} for i in range(1, 5)]
        agents = [{"pane_id": f"w1:p{i}", "agent": "claude"} for i in range(1, 4)]
        base = ["turn-forum", "--topic", "t", "--dry-run", "--run-dir", str(Path(self._tmp.name) / "r")]
        code, out, _ = self._cli(base + ["--member", "pane-2=law:posts=3", "--member", "pane-3=ops"], panes, agents)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual([(m["pane"], m["max_posts"], m["max_wakes"]) for m in data["members"]],
                         [("w1:p2", 3, 6), ("w1:p3", 8, 12)])
        code, _, notify = self._cli(base + ["--member", "pane-1=law", "--member", "pane-3=ops"], panes, agents)
        self.assertEqual(code, 2)
        self.assertIn("moderator", notify.call_args.args[2])
        code, _, _ = self._cli(base + ["--member", "pane-2=law", "--member", "pane-4=ops"], panes, agents)
        self.assertEqual(code, 2)  # pane-4 has no agent
        code, _, _ = self._cli(base + ["--member", "pane-2=law", "--member", "pane-9=ops"], panes, agents)
        self.assertEqual(code, 2)  # not a pane

    def test_daemon_child_gets_fixed_pane_ids_and_limits(self) -> None:
        os.environ["HERDR_PANE_ID"] = "w1:p1"
        panes = [{"pane_id": f"w1:p{i}", "label": f"pane-{i}"} for i in range(1, 4)]
        agents = [{"pane_id": f"w1:p{i}", "agent": "claude"} for i in range(1, 4)]
        run_dir = Path(self._tmp.name) / "r"
        argv = ["turn-forum", "start", "--member", "pane-2=law:posts=3", "--member", "pane-3=ops",
                "--role", "law=法務", "--topic", "t", "--minutes", "5", "--run-dir", str(run_dir)]
        with mock.patch.object(turns.subprocess, "Popen") as popen:
            popen.return_value.pid = 99
            code, out, _ = self._cli(argv, panes, agents)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["pid"], 99)
        child = popen.call_args.args[0]
        self.assertIn("--foreground", child)
        self.assertIn("--member=w1:p2=law:posts=3:wakes=6", child)
        self.assertIn("--member=w1:p3=ops:posts=8:wakes=12", child)
        self.assertIn("--role=law=法務", child)
        self.assertIn("--minutes=5.0", child)
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        reparsed = turns.extract_turn_forum_argv(child[2:])
        self.assertEqual(reparsed["member"], ["w1:p2=law:posts=3:wakes=6", "w1:p3=ops:posts=8:wakes=12"])

    def test_role_file_daemon_forwards_path_not_text(self) -> None:
        os.environ["HERDR_PANE_ID"] = "w1:p1"
        panes = [{"pane_id": f"w1:p{i}", "label": f"pane-{i}"} for i in range(1, 4)]
        agents = [{"pane_id": f"w1:p{i}", "agent": "claude"} for i in range(1, 4)]
        run_dir = Path(self._tmp.name) / "r"
        role_file = Path(self._tmp.name) / "role.md"
        role_file.write_text("long document content", encoding="utf-8")
        argv = ["turn-forum", "start", "--member=pane-2=law", "--member=pane-3=ops",
                "--topic=t", f"--run-dir={run_dir}", f"--role-file=law={role_file}"]
        with mock.patch.object(turns.subprocess, "Popen") as popen:
            popen.return_value.pid = 99
            code, _, _ = self._cli(argv, panes, agents)
        self.assertEqual(code, 0)
        child = popen.call_args.args[0]
        self.assertIn(f"--role-file=law={role_file.resolve()}", child)
        self.assertFalse(any("long document content" in arg for arg in child))
        reparsed = turns.extract_turn_forum_argv(child[2:])
        members, _ = turns._forum_options(reparsed)
        self.assertEqual(members[0].role_file_text, "long document content")

    def test_ledger_out_is_passed_to_the_daemon_child_and_must_be_absolute(self) -> None:
        os.environ["HERDR_PANE_ID"] = "w1:p1"
        panes = [{"pane_id": f"w1:p{i}", "label": f"pane-{i}"} for i in range(1, 4)]
        agents = [{"pane_id": f"w1:p{i}", "agent": "claude"} for i in range(1, 4)]
        run_dir = Path(self._tmp.name) / "r"
        ledger = Path(self._tmp.name) / "ledger.json"
        argv = ["turn-forum", "start", "--member", "pane-2=law", "--member", "pane-3=ops",
                "--topic", "t", "--run-dir", str(run_dir)]
        with mock.patch.object(turns.subprocess, "Popen") as popen:
            popen.return_value.pid = 99
            code, _out, _ = self._cli(argv + ["--ledger-out", str(ledger)], panes, agents)
        self.assertEqual(code, 0)
        child = popen.call_args.args[0]
        self.assertIn(f"--ledger-out={ledger}", child)
        self.assertEqual(turns.extract_turn_forum_argv(child[2:])["ledger_out"], ledger)
        with mock.patch.object(turns.subprocess, "Popen") as popen:
            code, _out, notify = self._cli(argv + ["--ledger-out", "rel.json"], panes, agents)
        self.assertEqual(code, 2)
        popen.assert_not_called()
        self.assertIn("絶対パス", notify.call_args.args[2])

    def test_foreground_writes_the_ledger_when_the_forum_ends(self) -> None:
        os.environ["HERDR_PANE_ID"] = "w1:p1"
        panes = [{"pane_id": f"w1:p{i}", "label": f"pane-{i}", "agent": "claude"} for i in range(1, 4)]
        agents = [{"pane_id": f"w1:p{i}", "agent": "claude"} for i in range(1, 4)]
        run_dir = Path(self._tmp.name) / "fg"
        ledger = Path(self._tmp.name) / "out" / "ledger.json"

        class FakeRun:
            def __init__(self, **_kw):
                pass

            def run(self):
                return "all-closed"

            def result_json(self):
                return {"members": [{"name": "a", "pane": "w1:p2"}, {"name": "b", "pane": "w1:p3"}],
                        "unseen_rebuttals": [{"seq": 7}], "rejections": [], "secret_rejections": []}

        with mock.patch.object(turns, "ForumRun", FakeRun):
            code, _out, _ = self._cli(
                ["turn-forum", "--foreground", "--member", "pane-2=a", "--member", "pane-3=b",
                 "--topic", "t", "--run-dir", str(run_dir), "--ledger-out", str(ledger)], panes, agents)
        self.assertEqual(code, 0)
        data = json.loads(ledger.read_text(encoding="utf-8"))
        self.assertEqual([(r["role"], r["pane"], r["agent"]) for r in data["roles"]],
                         [("a", "w1:p2", "claude"), ("b", "w1:p3", "claude")])
        self.assertEqual(data["incidents"], [{"tag": "undelivered-rebuttal", "note": "1 件（#7）"}])

    def test_forum_ledger_uses_post_numbers_and_identifiers_only(self) -> None:
        result = {
            "members": [
                {"name": "critic", "pane": "w1:p2"},
                {"name": "factcheck", "pane": "w1:p3"},
            ],
            "unseen_rebuttals": [
                {"seq": 15, "sender": "a", "to": "critic", "reply_to": 4, "stop_reason": "closed"},
                {"seq": 12, "sender": "a", "to": "factcheck", "reply_to": 3, "stop_reason": "posts"},
                {"seq": 15, "sender": "a", "to": "factcheck", "reply_to": 4, "stop_reason": "posts"},
            ],
            "rejections": [{"member": "critic", "wake": "w004", "block": 3, "code": "open-late"}],
            "secret_rejections": [{"member": "factcheck", "wake": "w002", "block": 1, "pattern": "api-key"}],
        }
        panes = {"result": {"panes": [{"pane_id": "w1:p2", "agent": "Cursor"}, {"pane_id": "w1:p3", "agent": None}]}}
        with mock.patch.object(turns, "herdr_json", return_value=panes):
            data = turns.forum_ledger("herdr", result)
        self.assertEqual(data["kind"], "forum")
        self.assertEqual(data["format"], turns.LEDGER_FORMAT)
        self.assertEqual(
            data["roles"],
            [{"role": "critic", "pane": "w1:p2", "agent": "cursor"},
             {"role": "factcheck", "pane": "w1:p3", "agent": None}],
        )
        self.assertEqual(
            data["incidents"],
            [
                {"tag": "undelivered-rebuttal", "note": "2 件（#12 #15）"},
                {"tag": "rejected-post",
                 "note": "2 件（critic/w004/block=3/open-late, factcheck/w002/block=1/secret）"},
            ],
        )
        with mock.patch.object(turns, "herdr_json", side_effect=RuntimeError("no server")):
            quiet = turns.forum_ledger("herdr", {"members": [{"name": "a", "pane": "w1:p2"}]})
        self.assertEqual(quiet["roles"], [{"role": "a", "pane": "w1:p2", "agent": None}])
        self.assertEqual(quiet["incidents"], [])

    def test_gitignore_hint(self) -> None:
        import shutil as _shutil
        import subprocess as _sp

        if _shutil.which("git") is None:
            self.skipTest("git not installed")
        repo = Path(self._tmp.name) / "repo"
        repo.mkdir()
        self.assertFalse(turns.forum_gitignore_hint(repo))  # not a work tree
        _sp.run(["git", "init", "-q", str(repo)], check=True)
        self.assertTrue(turns.forum_gitignore_hint(repo))
        (repo / ".gitignore").write_text("forum-notes/\n", encoding="utf-8")
        self.assertFalse(turns.forum_gitignore_hint(repo))

    def test_member_out_of_posts_may_still_answer_its_own_questions(self) -> None:
        forum = self._discussion("a", "b", "c", a={"max_posts": 1, "posts": 1})
        self._take(forum, "b", {"TO": "a", "KIND": "question", "body": "Q to a"},
                   {"TO": "c", "KIND": "question", "body": "Q to c"})
        # Asking a member that is out of posts is no longer "cannot answer".
        self.assertEqual(forum.members["b"].notices, [])
        self.assertEqual(self._take(forum, "a", {"TO": "b", "KIND": "answer", "IN_REPLY_TO": "1", "body": "A"}), 1)
        self.assertEqual(forum.members["a"].posts, 1)  # not counted for a ...
        self.assertEqual(forum.counted_total(), 3)  # ... but counted in the total
        board = (forum.run_dir / "board.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertTrue(json.loads(board[-1])["over_member_limit"])
        for block in (
            {"TO": "b", "KIND": "answer", "IN_REPLY_TO": "2", "body": "not mine"},
            {"TO": "b", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R"},
            {"TO": "b", "KIND": "answer", "IN_REPLY_TO": "3", "body": "answer to an answer"},
        ):
            with self.subTest(block=block):
                self.assertEqual(self._take(forum, "a", block, wake="w002"), 0)
                self.assertIn("発言数の上限（1）", forum.rejections[-1]["reason"])
        forum.total_posts = forum.counted_total()
        self._take(forum, "b", {"TO": "a", "KIND": "question", "body": "Q2"}, wake="w003")
        self.assertIn("全体の発言数の上限", forum.rejections[-1]["reason"])

    # -- named rebuttals to closed / exhausted members (issue #18) ---------
    def test_closed_member_is_woken_by_a_named_rebuttal_only(self) -> None:
        forum = self._discussion("a", "b", "c", a={"max_posts": 8})
        self._take(forum, "a", {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F"},
                   {"KIND": "close", "body": ""})
        forum.members["a"].cursor = len(forum.posts)
        self.assertTrue(forum.members["a"].closed)
        self._take(forum, "b", {"TO": "*", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R*"})
        self.assertFalse(forum.can_work("a"))  # a rebuttal to * does not wake a closed member
        self._take(forum, "c", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R"})
        slot = forum.slot("a", idle=True)
        self.assertTrue(slot.needs_work)
        self.assertEqual(slot.priority, 2)
        # Woken and read: nothing left to do.
        forum.members["a"].cursor = len(forum.posts)
        self.assertFalse(forum.can_work("a"))
        # The wake limit still applies.
        self._take(forum, "c", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R2"}, wake="w002")
        forum.members["a"].wakes = forum.members["a"].max_wakes
        self.assertFalse(forum.can_work("a"))

    def test_member_out_of_posts_may_reply_to_rebuttals_addressed_to_it(self) -> None:
        forum = self._discussion("a", "b", "c", a={"max_posts": 1})
        fact = {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F"}
        self.assertEqual(self._take(forum, "a", fact), 1)  # #1; a is now out of posts
        forum.members["a"].cursor = 1
        self._take(forum, "b", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R"})  # #2
        self.assertTrue(forum.can_work("a"))
        total = forum.counted_total()
        self.assertEqual(self._take(forum, "a", {"TO": "b", "KIND": "rebuttal", "IN_REPLY_TO": "2", "body": "RR"},
                                    wake="w002"), 1)  # #3
        self.assertEqual(forum.members["a"].posts, 1)  # not counted for a ...
        self.assertEqual(forum.counted_total(), total + 1)  # ... but counted in the total
        board = (forum.run_dir / "board.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertTrue(json.loads(board[-1])["over_member_limit"])
        self.assertEqual(forum.members["a"].rebuttal_replies, [2])
        # A second reply to the same rebuttal, and replies to posts that are not
        # rebuttals addressed to a, are refused.
        self._take(forum, "c", {"TO": "*", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R*"})  # #4
        for block in (
            {"TO": "b", "KIND": "agree", "IN_REPLY_TO": "2", "body": "again"},
            {"TO": "c", "KIND": "answer", "IN_REPLY_TO": "4", "body": "to a * rebuttal"},
            {"TO": "b", "KIND": "question", "body": "Q"},
        ):
            with self.subTest(block=block):
                self.assertEqual(self._take(forum, "a", block, wake="w003"), 0)
                self.assertEqual(forum.rejections[-1]["code"], "member-posts")
        # Up to the cap, one per rebuttal; then refused and no longer woken.
        for i in range(turns.FORUM_REBUTTAL_REPLIES_OVER_LIMIT - 1):
            self._take(forum, "b", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "3", "body": f"R{i}"},
                       wake=f"w1{i}")
            seq = len(forum.posts)
            self.assertEqual(self._take(forum, "a", {"TO": "b", "KIND": "agree", "IN_REPLY_TO": str(seq),
                                                     "body": "ok"}, wake=f"w2{i}"), 1)
        self.assertEqual(forum.rebuttal_replies_left(forum.members["a"]), 0)
        self._take(forum, "c", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "3", "body": "more"}, wake="w030")
        seq = len(forum.posts)
        forum.members["a"].cursor = seq - 1
        self.assertFalse(forum.can_work("a"))
        self.assertEqual(self._take(forum, "a", {"TO": "c", "KIND": "rebuttal", "IN_REPLY_TO": str(seq),
                                                 "body": "no"}, wake="w031"), 0)
        self.assertIn("残り 0 通", forum.rejections[-1]["reason"])
        self.assertEqual(forum.members["a"].posts, 1)

    def test_closed_member_out_of_posts_is_woken_by_a_named_rebuttal(self) -> None:
        forum = self._discussion("a", "b", a={"max_posts": 1})
        self._take(forum, "a", {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F"},
                   {"KIND": "close", "body": ""})
        forum.members["a"].cursor = len(forum.posts)
        self.assertTrue(forum.members["a"].closed)
        self.assertFalse(forum.can_work("a"))
        self._take(forum, "b", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R"})  # #3
        self.assertTrue(forum.can_work("a"))
        self.assertEqual(self._take(forum, "a", {"TO": "b", "KIND": "answer", "IN_REPLY_TO": "3", "body": "A"},
                                    wake="w002"), 1)
        self.assertEqual(forum.members["a"].posts, 1)

    def test_rebuttal_exception_is_for_rebuttals_addressed_to_the_member(self) -> None:
        forum = self._discussion("a", "b", "c", a={"max_posts": 1})
        self._take(forum, "c", {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F"})  # #1
        self._take(forum, "b", {"TO": "c", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R to c"})  # #2
        self._take(forum, "a", {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F2"})  # #3; a out of posts
        for kind in ("rebuttal", "agree", "answer"):
            with self.subTest(kind=kind):
                self.assertEqual(self._take(forum, "a", {"TO": "b", "KIND": kind, "IN_REPLY_TO": "2",
                                                         "body": "x"}, wake=f"w-{kind}"), 0)
                self.assertEqual(forum.rejections[-1]["code"], "member-posts")

    def test_reply_within_posts_uses_up_the_exception_for_that_rebuttal(self) -> None:
        forum = self._discussion("a", "b", a={"max_posts": 2})
        self._take(forum, "a", {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F"})  # #1
        self._take(forum, "b", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R"})  # #2
        self.assertEqual(self._take(forum, "a", {"TO": "b", "KIND": "agree", "IN_REPLY_TO": "2", "body": "ok"},
                                    wake="w002"), 1)  # within its posts; now out of posts
        self.assertEqual(forum.members["a"].posts, 2)
        self.assertEqual(self._take(forum, "a", {"TO": "b", "KIND": "rebuttal", "IN_REPLY_TO": "2",
                                                 "body": "again"}, wake="w003"), 0)
        self.assertEqual(forum.rejections[-1]["code"], "member-posts")
        self.assertEqual(forum.members["a"].rebuttal_replies, [])

    def test_named_rebuttal_after_the_exceptions_are_used_up_is_listed_undelivered(self) -> None:
        forum = self._discussion("a", "b", a={"max_posts": 1})
        self._take(forum, "a", {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F"})  # #1
        for i in range(turns.FORUM_REBUTTAL_REPLIES_OVER_LIMIT):
            self._take(forum, "b", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": f"R{i}"},
                       wake=f"wb{i}")
            seq = len(forum.posts)
            self.assertEqual(self._take(forum, "a", {"TO": "b", "KIND": "answer", "IN_REPLY_TO": str(seq),
                                                     "body": "A"}, wake=f"wa{i}"), 1)
            forum.members["a"].cursor = len(forum.posts)
        self._take(forum, "b", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "last"},
                   {"KIND": "close", "body": ""}, wake="wb9")
        last = len(forum.posts) - 1
        forum.members["b"].cursor = len(forum.posts)
        self.assertFalse(forum.can_work("a"))
        self.assertEqual(forum.end_reason(), "all-closed")
        forum.outcome = forum.end_reason()
        forum.write_result()
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        section = result.split("## 本人に届かなかった名指しの反論", 1)[1].split("\n## ", 1)[0]
        self.assertIn(f"#{last}（b）→ a", section)

    def test_unread_named_rebuttal_keeps_the_forum_from_ending_all_closed(self) -> None:
        forum = self._discussion("a", "b")
        self._take(forum, "a", {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F"})
        self._take(forum, "b", {"TO": "a", "KIND": "rebuttal", "IN_REPLY_TO": "1", "body": "R"},
                   {"KIND": "close", "body": ""})
        forum.members["b"].cursor = len(forum.posts)
        forum.members["a"].closed = True
        self.assertEqual(forum.end_reason(), "")
        forum.members["a"].cursor = len(forum.posts)
        self.assertEqual(forum.end_reason(), "all-closed")

    def test_note_mentions_the_rebuttal_exception(self) -> None:
        forum = self._discussion("a", "b")
        text = forum.note_text(forum.members["a"], "w001", len(forum.posts), Path("o.md"), "n")
        self.assertIn("自分宛て（名指し）の rebuttal", text)
        self.assertIn(f"残り {turns.FORUM_REBUTTAL_REPLIES_OVER_LIMIT} 通", text)

    # -- review fixes (pane-39) -------------------------------------------
    def test_open_does_not_use_the_broadcast_quota(self) -> None:
        forum = self._forum(self._members("a", "b"))
        forum.prepare()
        self._take(forum, "a", {"TO": "*", "KIND": "open", "body": "意見"})
        self.assertEqual(forum.members["a"].star_posts, 0)
        forum.phase = turns.FORUM_PHASE_DISCUSSION
        fact = {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F"}
        self.assertEqual(self._take(forum, "a", fact, fact, fact, wake="w002"), 3)
        self.assertEqual(forum.members["a"].star_posts, 3)

    def test_broadcast_question_is_rejected(self) -> None:
        forum = self._discussion("a", "b", "c")
        self.assertEqual(self._take(forum, "a", {"TO": "*", "KIND": "question", "body": "皆さん？"}), 0)
        self.assertIn("名指しで 1 人ずつ", forum.members["a"].notices[0])

    def test_note_names_only_own_and_broadcast_posts(self) -> None:
        forum = self._discussion("a", "b", "c")
        self._take(forum, "a", {"TO": "b", "KIND": "question", "body": "Q"})
        self._take(forum, "b", {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F"})
        note = forum.note_text(forum.members["c"], "w009", len(forum.posts), forum.run_dir / "o.md", "n")
        self.assertNotIn("0001.md", note)
        self.assertIn("0002.md", note)
        self.assertIn("あなた宛てでも全員宛てでもないもの）: 1 件", note)

    def test_cursor_moves_only_with_a_taken_reply(self) -> None:
        forum = self._discussion("a", "b")
        self._take(forum, "a", {"TO": "b", "KIND": "question", "body": "Q"})
        member = forum.members["b"]
        outbox = forum.run_dir / "outbox" / "b" / "w002.md"
        self.assertEqual(forum.take_reply(member, "w002", "incomplete", [], outbox, upto=1), 0)
        self.assertEqual(member.cursor, 0)
        text = forum_reply("n", {"KIND": "pass", "body": ""})
        forum.take_reply(member, "w002", *turns.parse_forum_reply(text, "n"), outbox, upto=None)
        self.assertEqual(member.cursor, 0)  # round-0 style wake: nothing marked read
        forum.take_reply(member, "w003", *turns.parse_forum_reply(text, "n"), outbox, upto=1)
        self.assertEqual(member.cursor, 1)
        forum.sealed = True
        self.assertEqual(forum.take_reply(member, "w004", *turns.parse_forum_reply(text, "n"), outbox, upto=1), 0)
        self.assertEqual(len(forum.posts), 3)

    def test_result_lists_undelivered_unread(self) -> None:
        forum = self._discussion("a", "b", "c")
        self._take(forum, "a", {"TO": "b", "KIND": "question", "body": "Q"},
                   {"TO": "*", "KIND": "fact", "SOURCE": "s", "body": "F"})
        forum.outcome = "time"
        forum.write_result()
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("- a: 0 件\n- b: 2 件\n- c: 1 件", result)

    def test_stop_lists_uncollected_wake_and_ignores_its_late_reply(self) -> None:
        import threading as _threading

        release = _threading.Event()

        def a(note, nonce):
            turns._FORUM_STOP.set()
            return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "A"})

        def b(note, nonce):
            release.wait(5)  # a worker that does not end in time
            return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "late"})

        forum, outcome, prompts, _ = self._run(self._members("a", "b"), {"a": a, "b": b}, join_seconds=0.05)
        self.assertEqual(outcome, "stopped")
        stuck = list(forum.threads.values())
        self.assertIn("b", forum.uncollected)
        result = (forum.run_dir / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn(f"- b {forum.uncollected['b']}", result)
        board_before = (forum.run_dir / "board.jsonl").read_text(encoding="utf-8")
        release.set()
        for thread in stuck:
            thread.join(5)
        self.assertEqual((forum.run_dir / "board.jsonl").read_text(encoding="utf-8"), board_before)
        self.assertNotIn("late", board_before)

    def test_register_lock_serializes_and_clears_stale_owner(self) -> None:
        with turns.forum_register_lock():
            with self.assertRaisesRegex(RuntimeError, "another forum is starting"):
                with turns.forum_register_lock(timeout_seconds=0.05):
                    pass
        lock_dir = turns._runner_registry_path("forums", "x").parent / ".register-lock"
        lock_dir.mkdir()
        (lock_dir / "pid").write_text("999999999", encoding="utf-8")
        with mock.patch.object(turns, "_pid_is_running", return_value=False):
            with turns.forum_register_lock(timeout_seconds=0.5):
                self.assertTrue(lock_dir.exists())
        self.assertFalse(lock_dir.exists())

    def test_foreground_refuses_a_run_dir_held_by_another_runner(self) -> None:
        os.environ["HERDR_PANE_ID"] = "w1:p1"
        panes = [{"pane_id": f"w1:p{i}", "label": f"pane-{i}"} for i in range(1, 4)]
        agents = [{"pane_id": f"w1:p{i}", "agent": "claude"} for i in range(1, 4)]
        run_dir = Path(self._tmp.name) / "held"
        run_dir.mkdir()
        with turns.claim_team_run(run_dir):
            code, _, notify = self._cli(
                ["turn-forum", "--foreground", "--member", "pane-2=a", "--member", "pane-3=b",
                 "--topic", "t", "--run-dir", str(run_dir)], panes, agents)
        self.assertEqual(code, 1)
        self.assertIn("別の進行役が使っています", notify.call_args.args[2])
        self.assertFalse(turns.forum_registry_path("w1:p2").exists())

    # -- integration with the real prompt_and_wait (only status and the
    # herdr CLI are fake) ----------------------------------------------------
    def _run_real(self, members, responders, *, status_script=None, **kwargs):
        import threading as _threading

        real_sleep = time.sleep
        by_pane = {m.pane: m.name for m in members}
        lock = _threading.Lock()
        working: dict[str, int] = {}
        prompts: list[dict] = []
        calls: dict[str, int] = {}

        def fake_status(herdr, pane, env=None):
            with lock:
                calls[pane] = calls.get(pane, 0) + 1
                count = calls[pane]
            if status_script is not None:
                scripted = status_script(pane, count)
                if scripted is not None:
                    if isinstance(scripted, BaseException):
                        raise scripted
                    return scripted
            with lock:
                if working.get(pane):
                    working[pane] -= 1
                    return "working"
            return "idle"

        def fake_json(herdr, args, env=None):
            if args[:2] == ["agent", "send-keys"]:
                return {}
            if args[:2] == ["agent", "prompt"]:
                pane, text = args[2], args[3]
                with lock:
                    prompts.append({"pane": pane, "text": text, "status_calls": calls.get(pane, 0)})
                meta = re.search(r"outbox=(\S+) nonce=(\S+)\]", text)
                note = re.search(r" note=(\S+) ", text)
                note_text = Path(note.group(1)).read_text(encoding="utf-8") if note else ""
                reply = responders[by_pane[pane]](note_text, meta.group(2))
                if reply is not None:
                    Path(meta.group(1)).write_text(reply, encoding="utf-8")
                with lock:
                    working[pane] = working.get(pane, 0) + 1
                return {}
            raise AssertionError(args)

        forum = self._forum(members, **kwargs)
        with mock.patch.object(turns, "agent_status", side_effect=fake_status), \
                mock.patch.object(turns, "herdr_json", side_effect=fake_json), \
                mock.patch.object(turns, "agent_read_text", side_effect=AssertionError("screen read")), \
                mock.patch.object(turns, "try_auto_yes_for_target", side_effect=AssertionError("auto-yes")), \
                mock.patch.object(turns, "notify_herdr"), \
                mock.patch.object(turns.time, "sleep", side_effect=lambda s: real_sleep(min(s, 0.002))):
            outcome = forum.run()
        return forum, outcome, prompts

    def test_real_wait_late_round_zero_open_still_gets_earlier_opens(self) -> None:
        notes: dict[str, list[str]] = {"a": [], "b": [], "c": []}
        started = time.monotonic()

        def responder(name):
            def reply(note, nonce):
                notes[name].append(note)
                if self._opening(note):
                    return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": f"{name} の意見"})
                return forum_reply(nonce, {"KIND": "pass", "body": ""})
            return reply

        def status(pane, count):
            # b is busy at first: it opens after a and c already did.
            if pane == "w1:p2" and time.monotonic() - started < 0.3:
                return "working"
            return None

        forum, outcome, prompts = self._run_real(
            self._members("a", "b", "c"), {n: responder(n) for n in "abc"}, status_script=status,
        )
        self.assertEqual(outcome, "quiet")
        opens = {p.sender: p.seq for p in forum.posts if p.kind == "open"}
        self.assertGreater(opens["b"], max(opens["a"], opens["c"]))
        b_round0 = [n for n in notes["b"] if self._opening(n)]
        self.assertEqual(len(b_round0), 1)
        self.assertNotIn("posts/", b_round0[0])
        later = "\n".join(n for n in notes["b"] if not self._opening(n))
        for name in ("a", "c"):
            self.assertIn(f"{opens[name]:04d}.md", later)

    def test_real_wait_failed_wake_redelivers_the_same_unread(self) -> None:
        notes: list[str] = []
        b_wakes = {"n": 0}

        def a(note, nonce):
            if self._opening(note):
                return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "A"})
            return forum_reply(nonce, {"KIND": "pass", "body": ""})

        def b(note, nonce):
            if self._opening(note):
                return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "B"})
            b_wakes["n"] += 1
            notes.append(note)
            if b_wakes["n"] <= 2:
                return None  # the wake and its reminder: no reply
            return forum_reply(nonce, {"KIND": "pass", "body": ""})

        forum, outcome, prompts = self._run_real(self._members("a", "b"), {"a": a, "b": b})
        self.assertEqual(outcome, "quiet")
        self.assertEqual(forum.members["b"].stalls, 1)
        self.assertEqual(forum.members["b"].state, "active")
        a_open = next(p.seq for p in forum.posts if p.sender == "a" and p.kind == "open")
        redelivered = [n for n in notes if f"{a_open:04d}.md" in n]
        self.assertEqual(len(redelivered), 2)  # first wake (failed) and the next one
        self.assertGreaterEqual(forum.members["b"].cursor, a_open)

    def test_real_wait_never_prompts_while_status_is_unreadable_or_unknown(self) -> None:
        def status(pane, count):
            if pane != "w1:p2":
                return None
            if count <= 2:
                return RuntimeError("agent get failed")
            if count <= 6:
                return "weird"
            return None

        reply = lambda note, nonce: forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "x"}) \
            if self._opening(note) else forum_reply(nonce, {"KIND": "pass", "body": ""})
        forum, outcome, prompts = self._run_real(self._members("a", "b"), {"a": reply, "b": reply}, status_script=status)
        to_b = [p for p in prompts if p["pane"] == "w1:p2"]
        self.assertTrue(to_b)
        self.assertGreater(to_b[0]["status_calls"], 6)
        self.assertEqual(forum.members["b"].state, "active")
        self.assertEqual(outcome, "quiet")

    def test_real_wait_stop_collects_complete_reply(self) -> None:
        def a(note, nonce):
            return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "A"})

        def b(note, nonce):
            turns._FORUM_STOP.set()  # stop while b is still "working"
            return forum_reply(nonce, {"TO": "*", "KIND": "open", "body": "B"})

        def status(pane, count):
            return "working" if pane == "w1:p2" and turns._FORUM_STOP.is_set() else None

        forum, outcome, prompts = self._run_real(self._members("a", "b"), {"a": a, "b": b}, status_script=status)
        self.assertEqual(outcome, "stopped")
        self.assertEqual(forum.uncollected, {})
        self.assertIn("B", [p.body for p in forum.posts])


class TurnAskTests(unittest.TestCase):
    """turn-ask: 単発の問いをファイルで受け取る。herdr はモックする。"""

    screen = ""  # what agent_read_text returns (the usage-limit hint reads it)

    def _pane(self, status="idle", pane_id="w3F:p4", label="worker"):
        return {"pane_id": pane_id, "label": label, "agent_status": status}

    def _herdr(
        self,
        panes,
        on_prompt=None,
        prompt_error=None,
        list_error=None,
        observe_working=True,
        after_prompt_status=None,
    ):
        calls: list[list[str]] = []
        phase = {"prompted": False, "working_seen": False, "prompts": 0}

        def current_panes():
            if list_error is not None and phase["prompted"]:
                raise list_error
            if list_error is not None and not phase["prompted"]:
                raise list_error
            current = panes() if callable(panes) else panes
            if after_prompt_status is not None and phase["prompted"]:
                busy = []
                for item in current:
                    row = dict(item)
                    row["agent_status"] = after_prompt_status
                    busy.append(row)
                return busy
            if not phase["prompted"] or not observe_working:
                return current
            # 送信後は一度 working を挟んでから元の状態に戻す
            if not phase["working_seen"]:
                phase["working_seen"] = True
                busy = []
                for item in current:
                    row = dict(item)
                    if row.get("agent_status") in {"idle", "done"}:
                        row["agent_status"] = "working"
                    busy.append(row)
                return busy
            return current

        def fake_json(herdr, args, env=None):
            calls.append(list(args))
            if args[:2] == ["pane", "list"]:
                return {"result": {"panes": current_panes()}}
            raise AssertionError(args)

        def fake_run(herdr, args, env=None, allow_empty=False, **_kw):
            calls.append(list(args))
            if args[:2] == ["agent", "wait"]:
                return None
            if args[:2] == ["agent", "prompt"]:
                phase["prompts"] += 1
                err = prompt_error(phase["prompts"]) if callable(prompt_error) else prompt_error
                if err is not None:
                    raise err
                phase["prompted"] = True
                phase["working_seen"] = False
                if on_prompt is not None:
                    on_prompt(args[2], args[3], phase["prompts"])
                return {"result": {}}
            if args[:2] == ["pane", "list"]:
                return {"result": {"panes": current_panes()}}
            raise AssertionError(args)

        return calls, fake_json, fake_run

    def _run_ask(
        self,
        argv,
        panes,
        on_prompt=None,
        prompt_error=None,
        list_error=None,
        observe_working=True,
        after_prompt_status=None,
        settle_ms=0,
    ):
        calls, fake_json, fake_run = self._herdr(
            panes,
            on_prompt=on_prompt,
            prompt_error=prompt_error,
            list_error=list_error,
            observe_working=observe_working,
            after_prompt_status=after_prompt_status,
        )
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(turns, "herdr_json", side_effect=fake_json), \
                mock.patch.object(turns, "herdr_run", side_effect=fake_run), \
                mock.patch.object(turns, "agent_read_text", side_effect=lambda *a, **k: self.screen), \
                mock.patch.object(turns.time, "sleep"), \
                mock.patch.object(turns, "ASK_WORKING_WAIT_MS", 0), \
                mock.patch.object(turns, "ASK_SETTLE_WAIT_MS", settle_ms), \
                redirect_stdout(out), redirect_stderr(err):
            code = turns.main(argv)
        stdout = out.getvalue().strip().splitlines()
        payload = json.loads(stdout[-1]) if stdout else {}
        return code, payload, calls, err.getvalue()

    def _argv(self, out, pane="w3F:p4", prompt="質問"):
        return [
            "turn-ask", "--pane", pane, "--out", str(out),
            "--prompt", prompt, "--timeout-min", "0.05",
        ]

    def _nonce_from(self, text: str) -> str:
        if "照合用の値だけにします: " in text:
            return text.split("照合用の値だけにします: ", 1)[1].splitlines()[0]
        return text.split("1行目を ", 1)[1].split("、", 1)[0]

    def test_extract_argv(self) -> None:
        self.assertIsNone(turns.extract_turn_ask_argv(["turn-dialog", "--to", "a"]))
        opts = turns.extract_turn_ask_argv(
            ["turn-ask", "--pane", "w3F:p4", "--out", "/tmp/a.md", "--prompt", "hello"]
        )
        self.assertEqual(opts["pane"], "w3F:p4")
        self.assertEqual(opts["prompt"], "hello")
        with self.assertRaises(RuntimeError):
            turns.extract_turn_ask_argv(["turn-ask", "--pane", "w3F:p4"])
        # --to is an alias of --pane (the same name as turn-ask-many).
        alias = turns.extract_turn_ask_argv(["turn-ask", "--to", "w3F:p4", "--out", "/tmp/a.md", "--prompt", "hello"])
        self.assertEqual(alias["pane"], "w3F:p4")

    def test_accepts_complete_answer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(_pane, text, _n):
                nonce = text.split("照合用の値だけにします: ", 1)[1].splitlines()[0]
                self.assertIn(str(out), text)
                self.assertIn("最終行は ANSWER_END だけにします。", text)
                self.assertNotIn("--wait", text)
                out.write_text(f"{nonce}\n本文です\nANSWER_END\n", encoding="utf-8")

            code, payload, calls, _err = self._run_ask(
                ["turn-ask", "--pane", "w3F:p4", "--out", str(out), "--prompt", "質問",
                 "--timeout-min", "0.05"],
                [self._pane("idle")],
                on_prompt=on_prompt,
            )
            self.assertEqual(code, 0)
            self.assertEqual(payload["result"], "accepted")
            self.assertEqual(payload["pane"], "w3F:p4")
            self.assertEqual(payload["out"], str(out))
            self.assertTrue(str(payload["nonce"]).startswith("NONCE-"))
            prompts = [c for c in calls if c[:2] == ["agent", "prompt"]]
            self.assertEqual(len(prompts), 1)
            self.assertNotIn("--wait", prompts[0])

    def test_nonce_mismatch_is_not_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            old = "NONCE-oldoldoldold\n古い回答\nANSWER_END\n"
            out.write_text(old, encoding="utf-8")

            def on_prompt(_pane, _text, _n):
                # 古いファイルを残したまま。nonce 不一致で弾く。
                return None

            code, payload, calls, _err = self._run_ask(
                ["turn-ask", "--pane", "worker", "--out", str(out), "--prompt", "質問",
                 "--timeout-min", "0.05"],
                [self._pane("done")],
                on_prompt=on_prompt,
            )
            self.assertEqual(code, 1)
            self.assertEqual(payload["result"], "incomplete")
            self.assertEqual(out.read_text(encoding="utf-8"), old)
            prompts = [c for c in calls if c[:2] == ["agent", "prompt"]]
            self.assertEqual(len(prompts), 2)  # 問い + 1回の催促

    def test_missing_end_mark_is_not_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(_pane, text, _n):
                nonce = self._nonce_from(text)
                out.write_text(f"{nonce}\n終端なしの本文\n", encoding="utf-8")

            code, payload, _calls, _err = self._run_ask(
                ["turn-ask", "--pane", "w3F:p4", "--out", str(out), "--prompt", "質問",
                 "--timeout-min", "0.05"],
                [self._pane("idle")],
                on_prompt=on_prompt,
            )
            self.assertEqual(code, 1)
            self.assertEqual(payload["result"], "incomplete")
            self.assertIn("終端行がない", payload.get("reason", ""))

    def test_partial_write_is_not_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(_pane, text, _n):
                nonce = self._nonce_from(text)
                # 書きかけ: nonce はあるが最終行が ANSWER_END ではない
                out.write_text(f"{nonce}\n途中まで書いた本文\nまだ続き", encoding="utf-8")

            code, payload, calls, _err = self._run_ask(
                ["turn-ask", "--pane", "w3F:p4", "--out", str(out), "--prompt", "質問",
                 "--timeout-min", "0.05"],
                [self._pane("idle")],
                on_prompt=on_prompt,
            )
            self.assertEqual(code, 1)
            self.assertEqual(payload["result"], "incomplete")
            prompts = [c for c in calls if c[:2] == ["agent", "prompt"]]
            self.assertEqual(len(prompts), 2)

    def test_unknown_status_does_not_send(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            code, payload, calls, _err = self._run_ask(
                ["turn-ask", "--pane", "w3F:p4", "--out", str(out), "--prompt", "質問",
                 "--timeout-min", "0.05"],
                [self._pane("unknown")],
            )
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")
            self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in calls))
            self.assertFalse(out.exists())

    def test_prompt_failure_is_delivery_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            code, payload, calls, _err = self._run_ask(
                ["turn-ask", "--pane", "w3F:p4", "--out", str(out), "--prompt", "質問",
                 "--timeout-min", "0.05"],
                [self._pane("idle")],
                prompt_error=RuntimeError("agent prompt failed"),
            )
            self.assertEqual(code, 3)
            self.assertEqual(payload["result"], "delivery_unknown")
            self.assertTrue(any(c[:2] == ["agent", "prompt"] for c in calls))

    def _refusal(self, code: str) -> "turns.HerdrCommandError":
        return turns.HerdrCommandError(
            "`herdr agent prompt w3F:p4 質問 --require-idle` exited 1",
            returncode=1,
            stdout="",
            stderr=json.dumps({"error": {"code": code, "message": "m"}, "id": "cli:agent:prompt"}),
        )

    def test_prompt_is_sent_with_require_idle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(_pane, text, _n):
                out.write_text(f"{self._nonce_from(text)}\n本文\nANSWER_END\n", encoding="utf-8")

            code, _payload, calls, _err = self._run_ask(self._argv(out), [self._pane("idle")], on_prompt=on_prompt)
            self.assertEqual(code, 0)
            prompts = [c for c in calls if c[:2] == ["agent", "prompt"]]
            self.assertEqual(prompts[0][-1], "--require-idle")

    def test_refused_before_input_is_not_sent(self) -> None:
        for error_code in ("agent_not_idle", "agent_blocked", "capability_unavailable"):
            with self.subTest(error_code=error_code), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "answer.md"
                code, payload, _calls, err = self._run_ask(
                    self._argv(out), [self._pane("idle")], prompt_error=self._refusal(error_code)
                )
                self.assertEqual(code, 2)
                self.assertEqual(payload["result"], "not_sent")
                self.assertIn(error_code, payload["reason"])
                self.assertIn("送っていない", err)

    def test_old_cli_without_flag_is_not_sent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            error = turns.HerdrCommandError(
                "exited 2",
                returncode=2,
                stdout="",
                stderr="error: unexpected argument '--require-idle' found\n\nUsage: herdr agent prompt <TARGET> <TEXT>\n",
            )
            code, payload, _calls, _err = self._run_ask(self._argv(out), [self._pane("idle")], prompt_error=error)
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")

    def test_other_herdr_errors_stay_delivery_unknown(self) -> None:
        cases = [
            self._refusal("agent_prompt_failed"),
            # The prompt text is quoted in the message; it must not be read as the code.
            turns.HerdrCommandError(
                '`herdr agent prompt w3F:p4 {"error":{"code":"agent_not_idle"}}` exited 1',
                returncode=1,
                stdout="",
                stderr="",
            ),
            turns.HerdrCommandError("exited 2", returncode=2, stdout="", stderr="error: unexpected argument '--other' found"),
        ]
        for error in cases:
            with self.subTest(error=str(error)), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "answer.md"
                code, payload, _calls, _err = self._run_ask(self._argv(out), [self._pane("idle")], prompt_error=error)
                self.assertEqual(code, 3)
                self.assertEqual(payload["result"], "delivery_unknown")

    def test_old_cli_detection_needs_exit_2_and_the_flag(self) -> None:
        cases = [
            turns.HerdrCommandError("x", returncode=1, stdout="", stderr="error: unexpected argument '--require-idle' found"),
            turns.HerdrCommandError("x", returncode=2, stdout="", stderr="error: something else"),
        ]
        for error in cases:
            with self.subTest(error=error.stderr, rc=error.returncode):
                self.assertIsNone(turns.turn_ask_refusal(error))

    def test_delivery_unknown_reason_does_not_quote_the_question(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            error = turns.HerdrCommandError(
                "`herdr agent prompt w3F:p4 秘密の問い --require-idle` exited 1: boom",
                returncode=1,
                stdout="",
                stderr="boom",
            )
            code, payload, _calls, err = self._run_ask(
                self._argv(out, prompt="秘密の問い"), [self._pane("idle")], prompt_error=error
            )
            self.assertEqual(code, 3)
            self.assertNotIn("秘密の問い", payload["reason"])
            self.assertNotIn("秘密の問い", err)
            self.assertIn("boom", payload["reason"])

    def test_refused_nudge_after_sent_question_is_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(_pane, text, _n):
                out.write_text(f"{self._nonce_from(text)}\n途中\n", encoding="utf-8")

            code, payload, calls, _err = self._run_ask(
                self._argv(out),
                [self._pane("idle")],
                on_prompt=on_prompt,
                prompt_error=lambda n: self._refusal("agent_not_idle") if n == 2 else None,
            )
            self.assertEqual(code, 1)
            self.assertEqual(payload["result"], "incomplete")
            self.assertEqual(len([c for c in calls if c[:2] == ["agent", "prompt"]]), 2)

    def test_herdr_run_keeps_command_output(self) -> None:
        proc = mock.Mock(returncode=1, stdout="", stderr='{"error":{"code":"agent_not_idle","message":"m"}}\n')
        with mock.patch.object(turns.subprocess, "run", return_value=proc):
            with self.assertRaises(turns.HerdrCommandError) as ctx:
                turns.herdr_run("herdr", ["agent", "prompt", "p", "t"], allow_empty=True)
        self.assertIsInstance(ctx.exception, RuntimeError)
        self.assertEqual(ctx.exception.returncode, 1)
        self.assertEqual(turns.herdr_command_error_code(ctx.exception), "agent_not_idle")
        self.assertIsNone(turns.herdr_command_error_code(RuntimeError('{"error":{"code":"agent_not_idle"}}')))

    def test_usage_limit_hint_on_incomplete_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            self.screen = "前の回答の本文\n  ⎿  You've hit your 5-hour limit · resets 4:10pm (Asia/Tokyo)\n❯ "
            code, payload, _calls, err = self._run_ask(self._argv(out), [self._pane("idle")])
            self.assertEqual(code, 1)
            self.assertEqual(payload["usage_limit_hint"], "You've hit your 5-hour limit · resets 4:10pm (Asia/Tokyo)")
            self.assertIn("使用量の上限らしき表示", err)
            self.assertNotIn("前の回答の本文", json.dumps(payload, ensure_ascii=False))

            def on_prompt(_pane, text, _n):
                out.write_text(f"{self._nonce_from(text)}\n本文\nANSWER_END\n", encoding="utf-8")

            code, payload, _calls, _err = self._run_ask(self._argv(out), [self._pane("idle")], on_prompt=on_prompt)
            self.assertEqual(code, 0)
            self.assertNotIn("usage_limit_hint", payload)

    def test_usage_limit_patterns(self) -> None:
        seen = [
            "You've hit your 5-hour limit · resets 4:10pm (Asia/Tokyo) · out of usage credits",
            "● Usage limit reached · set to continue automatically at 4:10pm",
            "■ You've hit your usage limit. Upgrade to Pro or try again in 2 days.",
            "Error: Monthly additional usage limit reached",
            "Your team's prepaid balance is used up",
            "You've reached your org's monthly usage limit",
        ]
        for line in seen:
            with self.subTest(line=line):
                with mock.patch.object(turns, "agent_read_text", return_value=f"x\n{line}\n"):
                    self.assertIsNotNone(turns.turn_ask_usage_limit_hint("h", "p"))
        for line in ("limit を超えない範囲で", "the rate limiter config", "答え: 5"):
            with self.subTest(line=line):
                with mock.patch.object(turns, "agent_read_text", return_value=line):
                    self.assertIsNone(turns.turn_ask_usage_limit_hint("h", "p"))
        with mock.patch.object(turns, "agent_read_text", side_effect=RuntimeError("no server")):
            self.assertIsNone(turns.turn_ask_usage_limit_hint("h", "p"))

    def test_first_line_must_equal_nonce(self) -> None:
        # 1行目に nonce を含むだけでは受理しない（parse_team_reply とは違う）
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.md"
            path.write_text("prefix NONCE-abc\nbody\nANSWER_END\n", encoding="utf-8")
            accepted, _ = turns.check_turn_ask_answer(path, "NONCE-abc")
            self.assertFalse(accepted)
            path.write_text("NONCE-abc\nbody\n", encoding="utf-8")
            accepted, _ = turns.check_turn_ask_answer(path, "NONCE-abc")
            self.assertFalse(accepted)
            path.write_text("NONCE-abc\nbody\nANSWER_END\n", encoding="utf-8")
            accepted, body = turns.check_turn_ask_answer(path, "NONCE-abc")
            self.assertTrue(accepted)
            self.assertEqual(body, "body")

    def test_herdr_oserror_before_send_is_not_sent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            code, payload, calls, _err = self._run_ask(
                self._argv(out),
                [self._pane("idle")],
                list_error=FileNotFoundError("herdr missing"),
            )
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")
            self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in calls))

    def test_oserror_after_prompt_still_emits_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(_pane, _text, _n):
                return None

            code, payload, calls, _err = self._run_ask(
                self._argv(out),
                [self._pane("idle")],
                on_prompt=on_prompt,
                list_error=None,
            )
            # 送信後の pane list だけ OSError にする
            calls2: list[list[str]] = []
            prompted = {"v": False}

            def fake_json(herdr, args, env=None):
                calls2.append(list(args))
                if args[:2] == ["pane", "list"]:
                    if prompted["v"]:
                        raise OSError("pane list failed")
                    return {"result": {"panes": [self._pane("idle")]}}
                raise AssertionError(args)

            def fake_run(herdr, args, env=None, allow_empty=False):
                calls2.append(list(args))
                if args[:2] == ["agent", "prompt"]:
                    prompted["v"] = True
                    return {"result": {}}
                raise AssertionError(args)

            stdout = io.StringIO()
            with mock.patch.object(turns, "herdr_json", side_effect=fake_json), \
                    mock.patch.object(turns, "herdr_run", side_effect=fake_run), \
                    mock.patch.object(turns.time, "sleep"), \
                    mock.patch.object(turns, "ASK_WORKING_WAIT_MS", 0), \
                    mock.patch.object(turns, "ASK_SETTLE_WAIT_MS", 0), \
                    redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                code = turns.main(self._argv(out))
            payload = json.loads(stdout.getvalue().strip().splitlines()[-1])
            self.assertIn(code, (1, 3))
            self.assertIn(payload["result"], ("incomplete", "delivery_unknown"))
            self.assertTrue(any(c[:2] == ["agent", "prompt"] for c in calls2))

    def test_duplicate_label_does_not_send(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            panes = [
                self._pane("idle", pane_id="w3F:p4", label="worker"),
                self._pane("idle", pane_id="w3F:p5", label="worker"),
            ]
            code, payload, calls, _err = self._run_ask(self._argv(out, pane="worker"), panes)
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")
            self.assertIn("一意でない", payload.get("reason", ""))
            self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in calls))

    def test_missing_pane_does_not_send(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            code, payload, calls, _err = self._run_ask(
                self._argv(out, pane="ghost"), [self._pane("idle")]
            )
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")
            self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in calls))

    def test_pane_list_runtime_error_does_not_send(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            code, payload, calls, _err = self._run_ask(
                self._argv(out),
                [self._pane("idle")],
                list_error=RuntimeError("no server"),
            )
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")
            self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in calls))

    def test_busy_timeout_does_not_send(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            code, payload, calls, _err = self._run_ask(
                ["turn-ask", "--pane", "w3F:p4", "--out", str(out),
                 "--prompt", "質問", "--timeout-min", "0.001"],
                [self._pane("working")],
            )
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")
            self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in calls))
            # It stopped because the pane stayed busy, not on an unexpected error.
            self.assertNotIn("turn-ask failed", payload.get("reason", ""))
            self.assertIn("working", payload.get("reason", ""))
            self.assertTrue(any(c[:2] == ["agent", "wait"] for c in calls))

    def test_busy_pane_is_waited_on_then_asked(self) -> None:
        states = iter(["working", "working"])

        def panes():
            return [self._pane(next(states, "idle"))]

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(pane, text, n):
                out.write_text(f"{self._nonce_from(text)}\n答え\nANSWER_END\n", encoding="utf-8")

            code, payload, calls, _err = self._run_ask(self._argv(out), panes, on_prompt=on_prompt)
        self.assertEqual(code, 0, payload)
        first_prompt = next(i for i, c in enumerate(calls) if c[:2] == ["agent", "prompt"])
        # The busy pane was waited on (status events) before the prompt; waits
        # after the prompt are the post-send waits (see TurnAskPostSendWaitTests).
        before = [c for c in calls[:first_prompt] if c[:2] == ["agent", "wait"]]
        self.assertGreaterEqual(len(before), 1)
        self.assertIn("idle", before[0])

    def test_blocked_after_send_does_not_remind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(_pane, text, _n):
                nonce = self._nonce_from(text)
                out.write_text(f"{nonce}\n途中\n", encoding="utf-8")

            code, payload, calls, _err = self._run_ask(
                self._argv(out),
                [self._pane("idle")],
                on_prompt=on_prompt,
                after_prompt_status="blocked",
            )
            self.assertEqual(code, 1)
            self.assertEqual(payload["result"], "incomplete")
            prompts = [c for c in calls if c[:2] == ["agent", "prompt"]]
            self.assertEqual(len(prompts), 1)

    def test_working_after_send_does_not_remind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(_pane, text, _n):
                nonce = self._nonce_from(text)
                out.write_text(f"{nonce}\n途中\n", encoding="utf-8")

            code, payload, calls, _err = self._run_ask(
                ["turn-ask", "--pane", "w3F:p4", "--out", str(out),
                 "--prompt", "質問", "--timeout-min", "0.001"],
                [self._pane("idle")],
                on_prompt=on_prompt,
                after_prompt_status="working",
            )
            self.assertEqual(code, 1)
            self.assertEqual(payload["result"], "incomplete")
            prompts = [c for c in calls if c[:2] == ["agent", "prompt"]]
            self.assertEqual(len(prompts), 1)

    def test_reminder_delivery_unknown_is_3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(_pane, text, n):
                nonce = self._nonce_from(text)
                out.write_text(f"{nonce}\n途中\n", encoding="utf-8")

            def prompt_error(n):
                if n >= 2:
                    return RuntimeError("reminder failed")
                return None

            code, payload, calls, _err = self._run_ask(
                self._argv(out),
                [self._pane("idle")],
                on_prompt=on_prompt,
                prompt_error=prompt_error,
            )
            self.assertEqual(code, 3)
            self.assertEqual(payload["result"], "delivery_unknown")
            self.assertEqual(len([c for c in calls if c[:2] == ["agent", "prompt"]]), 2)

    def test_reminder_not_sent_is_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(_pane, text, n):
                nonce = self._nonce_from(text)
                out.write_text(f"{nonce}\n途中\n", encoding="utf-8")

            def prompt_error(n):
                if n >= 2:
                    return FileNotFoundError("herdr missing")
                return None

            code, payload, _calls, _err = self._run_ask(
                self._argv(out),
                [self._pane("idle")],
                on_prompt=on_prompt,
                prompt_error=prompt_error,
            )
            self.assertEqual(code, 1)
            self.assertEqual(payload["result"], "incomplete")

    def test_reminder_failure_but_complete_file_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            saved = {"nonce": ""}

            def on_prompt(_pane, text, n):
                nonce = self._nonce_from(text)
                saved["nonce"] = nonce
                if n == 1:
                    out.write_text(f"{nonce}\n途中\n", encoding="utf-8")
                else:
                    out.write_text(f"{nonce}\n書き直した\nANSWER_END\n", encoding="utf-8")

            def prompt_error(n):
                if n >= 2:
                    nonce = saved["nonce"]
                    out.write_text(f"{nonce}\n書き直した\nANSWER_END\n", encoding="utf-8")
                    return RuntimeError("reminder failed")
                return None

            code, payload, _calls, _err = self._run_ask(
                self._argv(out),
                [self._pane("idle")],
                on_prompt=on_prompt,
                prompt_error=prompt_error,
            )
            self.assertEqual(code, 0)
            self.assertEqual(payload["result"], "accepted")

    def test_prompt_filenotfound_is_not_sent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            code, payload, calls, _err = self._run_ask(
                self._argv(out),
                [self._pane("idle")],
                prompt_error=FileNotFoundError("herdr missing"),
            )
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")
            self.assertTrue(any(c[:2] == ["agent", "prompt"] for c in calls))

    def test_reminder_rewrite_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(_pane, text, n):
                nonce = self._nonce_from(text)
                if n == 1:
                    out.write_text(f"{nonce}\n途中\n", encoding="utf-8")
                else:
                    out.write_text(f"{nonce}\n書き直した\nANSWER_END\n", encoding="utf-8")

            code, payload, calls, _err = self._run_ask(
                self._argv(out),
                [self._pane("idle")],
                on_prompt=on_prompt,
            )
            self.assertEqual(code, 0)
            self.assertEqual(payload["result"], "accepted")
            self.assertEqual(len([c for c in calls if c[:2] == ["agent", "prompt"]]), 2)

    def test_relative_out_empty_prompt_and_missing_prompt_file(self) -> None:
        code, payload, _calls, _err = self._run_ask(
            ["turn-ask", "--pane", "w3F:p4", "--out", "relative.md",
             "--prompt", "質問", "--timeout-min", "0.05"],
            [self._pane("idle")],
        )
        self.assertEqual(code, 2)
        self.assertEqual(payload["result"], "not_sent")

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            code, payload, _calls, _err = self._run_ask(
                self._argv(out, prompt="   "),
                [self._pane("idle")],
            )
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")

            missing = Path(tmp) / "no-such-prompt.md"
            code, payload, _calls, _err = self._run_ask(
                ["turn-ask", "--pane", "w3F:p4", "--out", str(out),
                 "--prompt-file", str(missing), "--timeout-min", "0.05"],
                [self._pane("idle")],
            )
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")

    def test_accepts_when_working_is_never_observed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"

            def on_prompt(_pane, text, _n):
                nonce = self._nonce_from(text)
                out.write_text(f"{nonce}\n速い返答\nANSWER_END\n", encoding="utf-8")

            code, payload, calls, _err = self._run_ask(
                self._argv(out),
                [self._pane("idle")],
                on_prompt=on_prompt,
                observe_working=False,
            )
            self.assertEqual(code, 0)
            self.assertEqual(payload["result"], "accepted")
            self.assertEqual(len([c for c in calls if c[:2] == ["agent", "prompt"]]), 1)

    def test_timeout_zero_and_nan_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            code, payload, calls, _err = self._run_ask(
                ["turn-ask", "--pane", "w3F:p4", "--out", str(out),
                 "--prompt", "質問", "--timeout-min", "0"],
                [self._pane("idle")],
            )
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")
            self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in calls))

            code, payload, calls, _err = self._run_ask(
                ["turn-ask", "--pane", "w3F:p4", "--out", str(out),
                 "--prompt", "質問", "--timeout-min", "nan"],
                [self._pane("idle")],
            )
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")

    def test_help_exits_zero_without_treating_as_invalid(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = turns.main(["turn-ask", "--help"])
        self.assertEqual(code, 0)
        self.assertIn("turn-ask", out.getvalue())

    def test_herdr_flag_is_accepted(self) -> None:
        opts = turns.extract_turn_ask_argv(
            ["turn-ask", "--pane", "w3F:p4", "--out", "/tmp/a.md",
             "--prompt", "hello", "--herdr", "/usr/bin/herdr"]
        )
        self.assertEqual(opts["pane"], "w3F:p4")
        self.assertEqual(opts["herdr"], "/usr/bin/herdr")

    def test_complete_file_waits_until_settled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.md"
            polls = {"n": 0}

            def panes():
                polls["n"] += 1
                # 送信前は idle。送信後しばらく working、そのあと idle。
                if polls["n"] <= 1:
                    return [self._pane("idle")]
                if polls["n"] < 6:
                    return [self._pane("working")]
                return [self._pane("idle")]

            def on_prompt(_pane, text, _n):
                nonce = self._nonce_from(text)
                out.write_text(f"{nonce}\n本文\nANSWER_END\n", encoding="utf-8")

            code, payload, _calls, _err = self._run_ask(
                self._argv(out),
                panes,
                on_prompt=on_prompt,
                observe_working=False,
                settle_ms=50,
            )
            self.assertEqual(code, 0)
            self.assertEqual(payload["result"], "accepted")
            self.assertGreaterEqual(polls["n"], 6)


class TurnAskManyTests(unittest.TestCase):
    """turn-ask-many: 複数のペインへ同時に問う。herdr はモックする。"""

    screen = ""

    PANES = [
        {"pane_id": "w1:p1", "label": "alpha", "agent_status": "idle"},
        {"pane_id": "w1:p2", "label": "beta", "agent_status": "idle"},
    ]

    def _run(self, argv, *, answer=None, prompt_error=None, panes=None):
        """``answer(pane, text)`` writes the reply; ``prompt_error(pane)`` → exception or None."""
        panes = self.PANES if panes is None else panes
        prompts: list[list[str]] = []
        lock = __import__("threading").Lock()

        def fake_json(_herdr, args, env=None):
            if args[:2] == ["pane", "list"]:
                return {"result": {"panes": [dict(p) for p in panes]}}
            raise AssertionError(args)

        def fake_run(_herdr, args, env=None, allow_empty=False, **_kw):
            if args[:2] == ["pane", "list"]:
                return fake_json(_herdr, args)
            if args[:2] == ["agent", "wait"]:
                return None
            if args[:2] == ["agent", "prompt"]:
                with lock:
                    prompts.append(list(args))
                err = prompt_error(args[2]) if prompt_error else None
                if err is not None:
                    raise err
                if answer is not None:
                    answer(args[2], args[3])
                return {"result": {}}
            raise AssertionError(args)

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(turns, "herdr_json", side_effect=fake_json), \
                mock.patch.object(turns, "herdr_run", side_effect=fake_run), \
                mock.patch.object(turns, "agent_read_text", side_effect=lambda *a, **k: self.screen), \
                mock.patch.object(turns.time, "sleep"), \
                mock.patch.object(turns, "ASK_WORKING_WAIT_MS", 0), \
                mock.patch.object(turns, "ASK_SETTLE_WAIT_MS", 0), \
                redirect_stdout(out), redirect_stderr(err):
            code = turns.main(argv)
        lines = [json.loads(line) for line in out.getvalue().strip().splitlines() if line.startswith("{")]
        return code, lines, prompts, err.getvalue()

    def _writer(self, outs: dict[str, Path]):
        def answer(pane, text):
            nonce = text.split("照合用の値だけにします: ", 1)[1].splitlines()[0]
            outs[pane].write_text(f"{nonce}\n{pane} の回答\nANSWER_END\n", encoding="utf-8")
        return answer

    def test_two_targets_in_parallel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outs = {"w1:p1": Path(tmp) / "a.md", "w1:p2": Path(tmp) / "b.md"}
            code, lines, prompts, _err = self._run(
                ["turn-ask-many", "--to", f"alpha={outs['w1:p1']}", "--to", f"w1:p2={outs['w1:p2']}",
                 "--prompt", "質問", "--timeout-min", "0.05"],
                answer=self._writer(outs),
            )
            self.assertEqual(code, 0)
            self.assertEqual(len(lines), 3)
            summary = lines[-1]
            self.assertEqual(summary["result"], "accepted")
            self.assertEqual([t["target"] for t in summary["targets"]], ["alpha", "w1:p2"])
            self.assertEqual([t["pane"] for t in summary["targets"]], ["w1:p1", "w1:p2"])
            self.assertEqual(len({t["nonce"] for t in summary["targets"]}), 2)
            self.assertEqual(sorted(p[2] for p in prompts), ["w1:p1", "w1:p2"])
            self.assertTrue(all(p[-1] == "--require-idle" for p in prompts))

    def test_one_delivery_unknown_does_not_stop_the_other(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outs = {"w1:p1": Path(tmp) / "a.md", "w1:p2": Path(tmp) / "b.md"}
            code, lines, _prompts, _err = self._run(
                ["turn-ask-many", "--to", f"w1:p1={outs['w1:p1']}", "--to", f"w1:p2={outs['w1:p2']}",
                 "--prompt", "質問", "--timeout-min", "0.05"],
                answer=self._writer(outs),
                prompt_error=lambda pane: RuntimeError("boom") if pane == "w1:p2" else None,
            )
            self.assertEqual(code, 3)
            results = {t["pane"]: t["result"] for t in lines[-1]["targets"]}
            self.assertEqual(results, {"w1:p1": "accepted", "w1:p2": "delivery_unknown"})

    def test_ledger_out_records_roles_agents_and_machine_incidents(self) -> None:
        panes = [
            {"pane_id": "w1:p1", "label": "alpha", "agent_status": "idle", "agent": "Claude"},
            {"pane_id": "w1:p2", "label": "beta", "agent_status": "idle", "agent": None},
            {"pane_id": "w1:p3", "label": "gamma", "agent_status": "idle", "agent": "codex"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            outs = {"w1:p1": Path(tmp) / "a.md", "w1:p2": Path(tmp) / "b.md", "w1:p3": Path(tmp) / "c.md"}
            ledger = Path(tmp) / "sub" / "ledger.json"
            code, _lines, _prompts, _err = self._run(
                ["turn-ask-many", "--to", f"alpha={outs['w1:p1']}", "--to", f"w1:p2={outs['w1:p2']}",
                 "--to", f"w1:p3={outs['w1:p3']}", "--to", f"nobody={tmp}/x.md",
                 "--role-name", "alpha=skeptic", "--prompt", "秘密の質問", "--timeout-min", "0.05",
                 "--ledger-out", str(ledger)],
                answer=self._writer(outs),
                prompt_error=lambda pane: RuntimeError("boom") if pane == "w1:p3" else None,
                panes=panes,
            )
            self.assertEqual(code, 3)
            data = json.loads(ledger.read_text(encoding="utf-8"))
            self.assertFalse(ledger.with_name("ledger.json.tmp").exists())
        self.assertEqual(data["format"], "herdr-turns/ledger")
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["kind"], "ask-many")
        self.assertEqual(
            data["roles"],
            [
                {"role": "skeptic", "pane": "w1:p1", "agent": "claude"},
                {"role": "p2", "pane": "w1:p2", "agent": None},
                {"role": "p3", "pane": "w1:p3", "agent": "codex"},
                {"role": "p4", "pane": "nobody", "agent": None},
            ],
        )
        self.assertEqual(
            data["incidents"],
            [
                {"tag": "send-busy", "note": "not_sent 1 件（p4）"},
                {"tag": "delivery-unknown", "note": "delivery_unknown 1 件（p3）"},
            ],
        )
        text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn("秘密の質問", text)
        self.assertNotIn("回答", text)
        self.assertNotIn("boom", text)

    def test_ledger_out_without_incidents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outs = {"w1:p1": Path(tmp) / "a.md", "w1:p2": Path(tmp) / "b.md"}
            ledger = Path(tmp) / "ledger.json"
            code, _lines, _prompts, _err = self._run(
                ["turn-ask-many", "--to", f"w1:p1={outs['w1:p1']}", "--to", f"w1:p2={outs['w1:p2']}",
                 "--prompt", "q", "--timeout-min", "0.05", "--ledger-out", str(ledger)],
                answer=self._writer(outs),
            )
            self.assertEqual(code, 0)
            data = json.loads(ledger.read_text(encoding="utf-8"))
        self.assertEqual([r["role"] for r in data["roles"]], ["p1", "p2"])
        self.assertEqual(data["incidents"], [])

    def test_bad_ledger_and_role_names_send_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = ["turn-ask-many", "--to", f"w1:p1={tmp}/a.md", "--to", f"w1:p2={tmp}/b.md", "--prompt", "q"]
            for extra, needle in (
                (["--ledger-out", "rel/ledger.json"], "絶対パス"),
                (["--ledger-out", f"{tmp}/a.md"], "--ledger-out"),
                (["--role-name", "w9:p9=x"], "--to に無い"),
                (["--role-name", "w1:p1"], "宛先=役名"),
                (["--role-name", "w1:p1=a", "--role-name", "w1:p1=b"], "2回"),
                (["--role-name", "w1:p1=p2"], "重なっている"),
            ):
                with self.subTest(extra=extra):
                    code, lines, prompts, err = self._run(base + extra)
                    self.assertEqual(code, 2)
                    self.assertEqual(prompts, [])
                    self.assertIn(needle, err)
            self.assertFalse((Path(tmp) / "rel").exists())

    def test_same_pane_twice_sends_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, lines, prompts, err = self._run(
                ["turn-ask-many", "--to", f"alpha={tmp}/a.md", "--to", f"w1:p1={tmp}/b.md", "--prompt", "q"],
            )
            self.assertEqual(code, 2)
            self.assertEqual(prompts, [])
            self.assertEqual(lines[-1]["result"], "not_sent")
            self.assertIn("同じペイン", err)

    def test_missing_target_is_not_sent_and_others_go_on(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outs = {"w1:p1": Path(tmp) / "a.md"}
            code, lines, prompts, _err = self._run(
                ["turn-ask-many", "--to", f"w1:p1={outs['w1:p1']}", "--to", f"nobody={tmp}/x.md",
                 "--prompt", "q", "--timeout-min", "0.05"],
                answer=self._writer(outs),
            )
            self.assertEqual(code, 2)
            results = [t["result"] for t in lines[-1]["targets"]]
            self.assertEqual(results, ["accepted", "not_sent"])
            self.assertEqual([p[2] for p in prompts], ["w1:p1"])

    def test_bad_arguments_send_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cases = [
                ["--to", f"w1:p1={tmp}/a.md", "--prompt", "q"],  # only one
                ["--to", f"w1:p1={tmp}/a.md", "--to", f"w1:p2={tmp}/a.md", "--prompt", "q"],  # same out
                ["--to", "w1:p1=a.md", "--to", f"w1:p2={tmp}/b.md", "--prompt", "q"],  # relative
                ["--to", f"w1:p1={tmp}/a.md", "--to", f"w1:p2={tmp}/b.md"],  # no question
                ["--to", "w1:p1", "--to", f"w1:p2={tmp}/b.md", "--prompt", "q"],  # no out
                ["--to", f"w1:p1={tmp}/a=b.md", "--to", f"w1:p2={tmp}/b.md", "--prompt", "q"],  # "=" in path
                ["--to", f"w1:p1={tmp}/a.md=q.md", "--to", f"w1:p2={tmp}/b.md", "--prompt", "q"],  # relative q
                ["--to", f"w1:p1={tmp}/q.md", "--to", f"w1:p2={tmp}/b.md", "--prompt-file", f"{tmp}/q.md"],
                ["--to", f"w1:p1={tmp}/a.md", "--to", f"w1:p2={tmp}/q.md={tmp}/q.md", "--prompt", "q"],
                [arg for i in range(9) for arg in ("--to", f"w1:p{i}={tmp}/o{i}.md")] + ["--prompt", "q"],
            ]
            Path(tmp, "q.md").write_text("問い", encoding="utf-8")
            Path("q.md").exists() and self.skipTest("q.md in cwd")
            for extra in cases:
                with self.subTest(extra=extra):
                    code, lines, prompts, _err = self._run(["turn-ask-many", *extra])
                    self.assertEqual(code, 2)
                    self.assertEqual(prompts, [])
                    self.assertEqual(lines[-1]["result"], "not_sent")

    def test_per_target_question_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            q = Path(tmp) / "q_beta.md"
            q.write_text("ベータだけの問い", encoding="utf-8")
            outs = {"w1:p1": Path(tmp) / "a.md", "w1:p2": Path(tmp) / "b.md"}
            code, _lines, prompts, _err = self._run(
                ["turn-ask-many", "--to", f"w1:p1={outs['w1:p1']}", "--to", f"w1:p2={outs['w1:p2']}={q}",
                 "--prompt", "共通の問い", "--timeout-min", "0.05"],
                answer=self._writer(outs),
            )
            self.assertEqual(code, 0)
            texts = {p[2]: p[3] for p in prompts}
            self.assertTrue(texts["w1:p1"].startswith("共通の問い"))
            self.assertTrue(texts["w1:p2"].startswith("ベータだけの問い"))

    def test_exit_code_takes_the_result_that_needs_most_attention(self) -> None:
        cases = {
            # (p1 error, p2 error) → expected exit code
            ("incomplete", None): 1,
            ("not_idle", "boom"): 3,
            ("incomplete", "not_idle"): 1,
        }
        not_idle = turns.HerdrCommandError(
            "x", returncode=1, stdout="", stderr=json.dumps({"error": {"code": "agent_not_idle", "message": "m"}})
        )
        for (first, second), expected in cases.items():
            with self.subTest(first=first, second=second), tempfile.TemporaryDirectory() as tmp:
                outs = {"w1:p1": Path(tmp) / "a.md", "w1:p2": Path(tmp) / "b.md"}
                behaviour = {"w1:p1": first, "w1:p2": second}

                def answer(pane, text):
                    if "照合用の値だけにします: " in text:
                        nonce = text.split("照合用の値だけにします: ", 1)[1].splitlines()[0]
                    else:  # the reminder
                        nonce = text.split("1行目を ", 1)[1].split("、", 1)[0]
                    end = "" if behaviour[pane] == "incomplete" else "ANSWER_END\n"
                    outs[pane].write_text(f"{nonce}\n回答\n{end}", encoding="utf-8")

                def error(pane):
                    return {"not_idle": not_idle, "boom": RuntimeError("boom")}.get(behaviour[pane])

                code, lines, _prompts, _err = self._run(
                    ["turn-ask-many", "--to", f"w1:p1={outs['w1:p1']}", "--to", f"w1:p2={outs['w1:p2']}",
                     "--prompt", "q", "--timeout-min", "0.05"],
                    answer=answer,
                    prompt_error=error,
                )
                self.assertEqual(code, expected)
                for line in lines[:-1]:
                    self.assertIn("target", line)
                self.assertIn("targets", lines[-1])

    def test_ambiguous_label_is_not_sent_and_others_go_on(self) -> None:
        panes = self.PANES + [{"pane_id": "w1:p3", "label": "beta", "agent_status": "idle"}]
        with tempfile.TemporaryDirectory() as tmp:
            outs = {"w1:p1": Path(tmp) / "a.md"}
            code, lines, prompts, _err = self._run(
                ["turn-ask-many", "--to", f"w1:p1={outs['w1:p1']}", "--to", f"beta={tmp}/b.md",
                 "--prompt", "q", "--timeout-min", "0.05"],
                answer=self._writer(outs),
                panes=panes,
            )
            self.assertEqual(code, 2)
            self.assertEqual([t["result"] for t in lines[-1]["targets"]], ["accepted", "not_sent"])
            self.assertEqual([p[2] for p in prompts], ["w1:p1"])

    def test_help_returns_zero(self) -> None:
        code, _lines, prompts, _err = self._run(["turn-ask-many", "-h"])
        self.assertEqual(code, 0)
        self.assertEqual(prompts, [])


class PostSendEventWaitTests(unittest.TestCase):
    """送った後の待ち（prompt_and_wait の後半、send_turn_ask_prompt）を状態イベントで待つ。"""

    @staticmethod
    def _herdr_error(code=None, *, returncode=1, stderr=None):
        if stderr is None:
            stderr = json.dumps({"error": {"code": code, "message": "m"}})
        return turns.HerdrCommandError("x", returncode=returncode, stdout="", stderr=stderr)

    def _drive(self, statuses, *, wait_reply=None, auto_yes=True, timeout_ms=5000):
        """prompt_and_wait を回し、(呼び出しの記録, sleep の引数) を返す。"""
        status_iter = iter(statuses)
        last = statuses[-1]
        calls: list[list[str]] = []
        sleeps: list[float] = []

        def fake_status(*_a, **_k):
            value = next(status_iter, last)
            calls.append(["status", value])
            return value

        def fake_json(_herdr, args, **_k):
            calls.append(list(args))
            return {}

        def fake_run(_herdr, args, **_k):
            calls.append(list(args))
            if args[:2] != ["agent", "wait"]:
                raise AssertionError(args)
            reply = wait_reply(len([c for c in calls if c[:2] == ["agent", "wait"]])) if wait_reply else None
            if isinstance(reply, BaseException):
                raise reply
            return reply

        with mock.patch.object(turns, "prepare_agent"), \
                mock.patch.object(turns, "herdr_json", side_effect=fake_json), \
                mock.patch.object(turns, "herdr_run", side_effect=fake_run), \
                mock.patch.object(turns, "agent_status", side_effect=fake_status), \
                mock.patch.object(turns, "try_auto_yes_for_target") as yes, \
                mock.patch.object(turns.time, "sleep", side_effect=sleeps.append):
            turns.prompt_and_wait(
                "herdr", "w1:p1", "x", timeout_ms=timeout_ms, poll_seconds=1.0, auto_yes=auto_yes
            )
        self.yes = yes
        return calls, sleeps

    @staticmethod
    def _waits(calls):
        return [c for c in calls if c[:2] == ["agent", "wait"]]

    def _assert_chunk(self, wait, seconds):
        # The cap is the chunk, less the few microseconds already spent.
        timeout_ms = int(wait[wait.index("--timeout") + 1])
        self.assertLessEqual(timeout_ms, int(seconds * 1000))
        self.assertGreater(timeout_ms, int(seconds * 1000) - 100)

    def test_working_turn_is_waited_on_with_status_events(self) -> None:
        calls, sleeps = self._drive(["idle", "idle", "working", "idle"])
        waits = self._waits(calls)
        self.assertEqual(len(waits), 1)
        wait = waits[0]
        self.assertEqual(wait[:3], ["agent", "wait", "w1:p1"])
        until = [wait[i + 1] for i, v in enumerate(wait) if v == "--until"]
        self.assertEqual(sorted(until), ["blocked", "done", "idle", "unknown"])
        # One wait while working is capped at POST_PROMPT_EVENT_CHUNK_S.
        self._assert_chunk(wait, turns.POST_PROMPT_EVENT_CHUNK_S)
        prompt = next(i for i, c in enumerate(calls) if c[:2] == ["agent", "prompt"])
        self.assertGreater(calls.index(wait), prompt)
        self.assertEqual(sleeps, [])  # no fixed sleep after the prompt

    def test_server_timeout_keeps_using_events(self) -> None:
        calls, sleeps = self._drive(
            ["idle", "idle", "working", "working", "idle"],
            wait_reply=lambda _n: self._herdr_error("timeout"),
        )
        self.assertEqual(len(self._waits(calls)), 2)
        self.assertEqual(sleeps, [])

    def test_older_herdr_falls_back_to_fixed_polling_once(self) -> None:
        unsupported = self._herdr_error(returncode=2, stderr="error: unrecognized subcommand 'wait'")
        calls, sleeps = self._drive(
            ["idle", "idle", "working", "working", "working", "idle"],
            wait_reply=lambda _n: unsupported,
        )
        # Tried once, then the old 1 s sleep for every later tick.
        self.assertEqual(len(self._waits(calls)), 1)
        self.assertGreaterEqual(sleeps.count(1.0), 2)

    def test_idle_grace_ticks_stay_one_poll_long(self) -> None:
        # Never sees work: the grace counts ticks; each tick waits at most one poll.
        calls, _sleeps = self._drive(["idle"])
        waits = self._waits(calls)
        self.assertEqual(len(waits), turns.DEFAULT_IDLE_GRACE - 1)
        for wait in waits:
            self._assert_chunk(wait, 1.0)
            until = [wait[i + 1] for i, v in enumerate(wait) if v == "--until"]
            self.assertNotIn("idle", until)
        # The Enter nudge at the eighth idle tick is unchanged.
        self.assertEqual(sum(1 for c in calls if c[:2] == ["agent", "send-keys"]), 1)

    def test_blocked_with_auto_yes_retries_every_poll(self) -> None:
        calls, _sleeps = self._drive(["idle", "idle", "blocked", "blocked", "idle"])
        self.assertEqual(self.yes.call_count, 2)
        for wait in self._waits(calls):
            self._assert_chunk(wait, 1.0)

    def test_blocked_without_auto_yes_waits_a_whole_chunk(self) -> None:
        calls, _sleeps = self._drive(["idle", "idle", "blocked", "idle"], auto_yes=False)
        self.yes.assert_not_called()
        wait = self._waits(calls)[0]
        self._assert_chunk(wait, turns.POST_PROMPT_EVENT_CHUNK_S)

    def test_stop_request_is_noticed_after_an_event_wait(self) -> None:
        stop = turns.threading.Event()

        def reply(_n):
            stop.set()
            return None

        status_iter = iter(["idle", "idle", "working"])
        with mock.patch.object(turns, "prepare_agent"), \
                mock.patch.object(turns, "herdr_json", return_value={}), \
                mock.patch.object(turns, "herdr_run", side_effect=lambda _h, args, **_k: reply(0)), \
                mock.patch.object(turns, "agent_status", side_effect=lambda *a, **k: next(status_iter, "working")), \
                mock.patch.object(turns.time, "sleep"):
            with self.assertRaises(turns.HubStopRequested):
                turns.prompt_and_wait("herdr", "w1:p1", "x", timeout_ms=5000, poll_seconds=1.0, stop_event=stop)

    def test_turn_ask_post_send_waits_use_events(self) -> None:
        phases = iter(["idle", "working", "working", "idle"])
        calls: list[list[str]] = []

        def fake_pane_status(_herdr, _pane, env=None):
            return next(phases, "idle"), "w1:p1"

        def fake_run(_herdr, args, **_k):
            calls.append(list(args))
            return None

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "a.md"
            with mock.patch.object(turns, "turn_ask_pane_status", side_effect=fake_pane_status), \
                    mock.patch.object(turns, "herdr_run", side_effect=fake_run), \
                    mock.patch.object(turns, "ASK_WORKING_WAIT_MS", 60_000), \
                    mock.patch.object(turns.time, "sleep") as sleep:
                turns.send_turn_ask_prompt("herdr", "w1:p1", "q", 60_000, out=out, nonce="N", poll_seconds=1.0)
        self.assertEqual(calls[0][:2], ["agent", "prompt"])
        waits = [c for c in calls if c[:2] == ["agent", "wait"]]
        self.assertGreaterEqual(len(waits), 2)
        until = lambda w: sorted(w[i + 1] for i, v in enumerate(w) if v == "--until")  # noqa: E731
        self.assertEqual(until(waits[0]), ["working"])
        self.assertEqual(until(waits[-1]), ["blocked", "done", "idle"])
        self.assertTrue(all(w[2] == "w1:p1" for w in waits))
        sleep.assert_not_called()


class TurnNotifyTests(unittest.TestCase):
    """turn-notify: a one-way message, sent only once the pane is idle / done."""

    @staticmethod
    def _err(code):
        stderr = json.dumps({"error": {"code": code, "message": "m"}})
        return turns.HerdrCommandError("x", returncode=1, stdout="", stderr=stderr)

    def _run(self, argv, *, statuses=("idle",), prompt_results=(None,), wait_error=None, pane_id="w1:p1",
             queue=False, enqueue_result=None, queue_states=("queued",), agent_get="idle",
             dequeue_refused=False, notice=False, sender=None, screen=""):
        """``statuses`` is read one per ``pane list`` (the last repeats).

        ``prompt_results`` are raised (exceptions) or ignored, one per prompt.
        ``queue`` is the server's agent_input_queue capability. ``enqueue_result``
        is raised (exception) or used as the enqueued item's state; ``queue_states``
        are returned one per ``agent queue`` (the last repeats).
        """
        queue_iter = iter(queue_states)
        last_queue = [queue_states[-1]]
        status_iter = iter(statuses)
        last = [statuses[-1]]
        prompt_iter = iter(prompt_results)
        calls: list[list[str]] = []
        waited_timeouts: list[float | None] = []
        self.waited_timeouts = waited_timeouts

        def current_status():
            try:
                last[0] = next(status_iter)
            except StopIteration:
                pass
            return last[0]

        def fake_json(_herdr, args, env=None):
            calls.append(list(args))
            if args[:2] == ["pane", "list"]:
                status = current_status()
                if status == "missing":
                    return {"result": {"panes": []}}
                return {"result": {"panes": [{"pane_id": pane_id, "label": "worker", "agent_status": status}]}}
            if args[:2] == ["status", "--json"]:
                if queue in ("unlisted", "unlisted-old"):
                    return {"server": {"capabilities": {"agent_prompt_require_idle": True}}}
                return {"server": {"capabilities": {"agent_input_queue": queue, "agent_queue_failure_notice": notice}}}
            if args[:2] == ["agent", "get"]:
                return {"result": {"agent": {"agent_status": agent_get}}}
            if args[:2] == ["agent", "enqueue"]:
                if notice == "not-an-agent" and "--notify-failure" in args:
                    raise self._err("notify_target_not_found")
                if isinstance(enqueue_result, BaseException):
                    raise enqueue_result
                state = enqueue_result or "queued"
                return {"result": {"type": "agent_enqueued", "item": {"id": "q7", "pane_id": pane_id, "state": state}}}
            if args == ["agent", "queue"]:
                if queue == "unlisted-old":
                    raise self._err("unknown_method")
                return {"result": {"items": []}}
            if args[:2] == ["agent", "queue"]:
                try:
                    last_queue[0] = next(queue_iter)
                except StopIteration:
                    pass
                return {"result": {"items": [{"id": "q7", "pane_id": pane_id, "state": last_queue[0]}]}}
            if args[:2] == ["agent", "dequeue"]:
                if last_queue[0] != "queued" or dequeue_refused:
                    raise self._err("queue_item_not_queued")
                last_queue[0] = "cancelled"
                return {"result": {"item": {"id": "q7", "state": "cancelled"}}}
            raise AssertionError(args)

        def fake_run(_herdr, args, env=None, allow_empty=False, **_kw):
            calls.append(list(args))
            if args[:2] == ["agent", "wait"]:
                waited_timeouts.append(_kw.get("timeout_s"))
                if wait_error is not None:
                    raise wait_error
                return {}
            if args[:2] == ["agent", "prompt"]:
                try:
                    result = next(prompt_iter)
                except StopIteration:
                    result = None
                if isinstance(result, BaseException):
                    raise result
                return {}
            raise AssertionError(args)

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(turns, "herdr_json", side_effect=fake_json), \
                mock.patch.object(turns, "herdr_run", side_effect=fake_run), \
                mock.patch.object(turns, "agent_read_text", return_value=screen), \
                mock.patch.dict(os.environ, {"HERDR_PANE_ID": sender or ""}), \
                mock.patch.object(turns.time, "sleep") as sleep, \
                redirect_stdout(out), redirect_stderr(err):
            code = turns.main(argv)
        lines = [line for line in out.getvalue().strip().splitlines() if line.startswith("{")]
        payload = json.loads(lines[-1]) if lines else {}
        return code, payload, calls, sleep, err.getvalue()

    @staticmethod
    def _prompts(calls):
        return [c for c in calls if c[:2] == ["agent", "prompt"]]

    @staticmethod
    def _waits(calls):
        return [c for c in calls if c[:2] == ["agent", "wait"]]

    @staticmethod
    def _enqueues(calls):
        return [c for c in calls if c[:2] == ["agent", "enqueue"]]

    def test_queue_capable_server_gets_the_text_queued_and_returns_at_once(self) -> None:
        code, payload, calls, sleep, _err = self._run(
            ["turn-notify", "--pane", "worker", "--text", "hello\n", "--wait-min", "5"], queue=True
        )
        self.assertEqual(code, 0)
        self.assertEqual(payload["result"], "queued")
        self.assertEqual(payload["queue_id"], "q7")
        self.assertEqual(self._enqueues(calls), [["agent", "enqueue", "worker", "hello", "--ttl", "300"]])
        self.assertEqual(self._prompts(calls), [])
        self.assertEqual(self._waits(calls), [])
        sleep.assert_not_called()

    def test_queue_default_wait_is_long_but_standing_by_is_not(self) -> None:
        argv = ["turn-notify", "--pane", "worker", "--text", "x"]
        _code, _payload, calls, *_ = self._run(argv, queue=True)
        self.assertEqual(self._enqueues(calls)[0][-2:], ["--ttl", "28800"])
        _code, _payload, calls, *_ = self._run(argv + ["--wait-delivered"], queue=True, queue_states=("delivered",))
        self.assertEqual(self._enqueues(calls)[0][-2:], ["--ttl", "1800"])

    def test_sender_is_named_for_the_failure_notice_when_supported(self) -> None:
        argv = ["turn-notify", "--pane", "worker", "--text", "x"]
        _code, payload, calls, *_ = self._run(argv, queue=True, notice=True, sender="w9:p9")
        self.assertEqual(self._enqueues(calls)[0][-2:], ["--notify-failure", "w9:p9"])
        self.assertEqual(payload["notify_failure"], "w9:p9")
        for kwargs, extra in (({"notice": False, "sender": "w9:p9"}, []), ({"notice": True}, []),
                              ({"notice": True, "sender": "w9:p9", "queue_states": ("delivered",)}, ["--wait-delivered"])):
            with self.subTest(kwargs=kwargs):
                _code, payload, calls, *_ = self._run(argv + extra, queue=True, **kwargs)
                self.assertNotIn("--notify-failure", self._enqueues(calls)[0])
                self.assertNotIn("notify_failure", payload)

    def test_sender_that_is_not_an_agent_still_gets_its_text_queued(self) -> None:
        code, payload, calls, *_ = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x"], queue=True, notice="not-an-agent", sender="w9:p9"
        )
        self.assertEqual((code, payload["result"]), (0, "queued"))
        self.assertNotIn("notify_failure", payload)
        self.assertNotIn("--notify-failure", self._enqueues(calls)[-1])

    def test_unclear_enqueue_failure_with_a_notice_is_not_repeated(self) -> None:
        for error, result in ((turns.HerdrCommandError("x", returncode=1, stdout="", stderr="broken pipe"),
                               "delivery_unknown"), (self._err("queue_full"), "not_sent")):
            with self.subTest(result=result):
                _code, payload, calls, *_ = self._run(
                    ["turn-notify", "--pane", "worker", "--text", "x"], queue=True, notice=True, sender="w9:p9",
                    enqueue_result=error,
                )
                self.assertEqual(payload["result"], result)
                self.assertEqual(len(self._enqueues(calls)), 1)

    def test_usage_hint_is_read_before_our_own_text_is_on_screen(self) -> None:
        with mock.patch.object(turns, "turn_ask_usage_limit_hint", side_effect=RuntimeError("stop here")):
            _code, payload, calls, *_ = self._run(["turn-notify", "--pane", "worker", "--text", "x"], queue=True)
        self.assertEqual(payload["result"], "not_sent")
        self.assertEqual(self._enqueues(calls), [])

    def test_target_that_looks_out_of_usage_is_reported_but_still_sent(self) -> None:
        screen = "Error: Monthly additional usage limit reached\n"
        for queue, result in ((True, "queued"), (False, "sent")):
            with self.subTest(queue=queue):
                code, payload, _calls, _sleep, err = self._run(
                    ["turn-notify", "--pane", "worker", "--text", "x"], queue=queue, screen=screen
                )
                self.assertEqual((code, payload["result"]), (0, result))
                self.assertEqual(payload["usage_limit_hint"], screen.strip())
                self.assertIn("上限", err)

    def test_capability_missing_from_status_is_probed_with_a_read_only_queue_call(self) -> None:
        _code, payload, calls, *_ = self._run(["turn-notify", "--pane", "worker", "--text", "x"], queue="unlisted")
        self.assertEqual(payload["result"], "queued")
        self.assertIn(["agent", "queue"], calls)

    def test_old_server_without_the_queue_falls_back_to_prompt(self) -> None:
        _code, payload, calls, *_ = self._run(["turn-notify", "--pane", "worker", "--text", "x"], queue="unlisted-old")
        self.assertEqual(payload["result"], "sent")
        self.assertEqual(self._enqueues(calls), [])

    def test_queue_delivered_at_once_reports_sent(self) -> None:
        code, payload, _calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x"], queue=True, enqueue_result="delivered"
        )
        self.assertEqual((code, payload["result"]), (0, "sent"))

    def test_wait_delivered_polls_the_queue_until_delivered(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x", "--wait-delivered"],
            queue=True, queue_states=("queued", "queued", "delivered"),
        )
        self.assertEqual((code, payload["result"]), (0, "sent"))
        self.assertEqual(len([c for c in calls if c[:2] == ["agent", "queue"]]), 3)

    def test_wait_delivered_expired_is_not_sent_and_failed_is_unknown(self) -> None:
        code, payload, *_ = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x", "--wait-delivered"], queue=True, queue_states=("expired",)
        )
        self.assertEqual((code, payload["result"]), (2, "not_sent"))
        code, payload, *_ = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x", "--wait-delivered"], queue=True, queue_states=("failed",)
        )
        self.assertEqual((code, payload["result"]), (3, "delivery_unknown"))

    def test_wait_delivered_timeout_takes_the_item_back(self) -> None:
        code, payload, calls, *_ = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x", "--wait-delivered", "--wait-min", "0.01"],
            queue=True, queue_states=("queued",),
        )
        self.assertEqual((code, payload["result"]), (2, "not_sent"))
        self.assertEqual(payload["queue_state"], "cancelled")
        self.assertIn(["agent", "dequeue", "q7"], calls)

    def test_wait_delivered_timeout_that_raced_a_delivery_reports_sent(self) -> None:
        # The dequeue is refused because the item went out in the meantime.
        code, payload, *_ = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x", "--wait-delivered", "--wait-min", "0"],
            queue=True, queue_states=("delivered",),
        )
        self.assertEqual((code, payload["result"]), (0, "sent"))

    def test_wait_delivered_timeout_while_typing_is_unknown_and_says_it_will_arrive(self) -> None:
        code, payload, *_ = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x", "--wait-delivered", "--wait-min", "0"],
            queue=True, queue_states=("delivering",),
        )
        self.assertEqual((code, payload["result"]), (3, "delivery_unknown"))
        self.assertIn("届く見込み", payload["reason"])

    def test_wait_delivered_timeout_whose_cancel_keeps_failing_warns_it_may_arrive(self) -> None:
        code, payload, calls, *_ = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x", "--wait-delivered", "--wait-min", "0"],
            queue=True, queue_states=("queued",), dequeue_refused=True,
        )
        self.assertEqual((code, payload["result"]), (3, "delivery_unknown"))
        self.assertIn("後から届くことがある", payload["reason"])
        self.assertEqual(len([c for c in calls if c[:2] == ["agent", "dequeue"]]), 2)

    def test_new_refusal_codes_mean_not_typed(self) -> None:
        for code in ("agent_user_drafting", "agent_settling"):
            with self.subTest(code=code):
                self.assertIsNotNone(turns.turn_ask_refusal(self._err(code)))
                self.assertIn(code, turns.PROMPT_REFUSED_BUSY_CODES)

    def test_user_drafting_refusal_waits_again(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x", "--wait-min", "1"],
            prompt_results=(self._err("agent_user_drafting"), None),
        )
        self.assertEqual((code, payload["result"]), (0, "sent"))
        self.assertEqual(len(self._prompts(calls)), 2)

    def test_server_refusal_of_enqueue_is_not_sent(self) -> None:
        code, payload, *_ = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x"], queue=True, enqueue_result=self._err("queue_full")
        )
        self.assertEqual((code, payload["result"]), (2, "not_sent"))
        self.assertIn("queue_full", payload["reason"])

    def test_skip_blocked_with_queue_does_not_enqueue(self) -> None:
        code, payload, calls, *_ = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x", "--skip-blocked"], queue=True, agent_get="blocked"
        )
        self.assertEqual((code, payload["result"]), (2, "not_sent"))
        self.assertEqual(self._enqueues(calls), [])

    def test_via_prompt_ignores_the_queue_and_via_queue_forces_it(self) -> None:
        _code, payload, calls, *_ = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x", "--via", "prompt"], queue=True
        )
        self.assertEqual(payload["result"], "sent")
        self.assertEqual(self._enqueues(calls), [])
        _code, payload, calls, *_ = self._run(
            ["turn-notify", "--pane", "worker", "--text", "x", "--via", "queue"], queue=False
        )
        self.assertEqual(payload["result"], "queued")
        self.assertEqual(len(self._enqueues(calls)), 1)

    def test_idle_pane_is_sent_with_require_idle(self) -> None:
        code, payload, calls, _sleep, _err = self._run(["turn-notify", "--pane", "worker", "--text", "hello\n"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["result"], "sent")
        self.assertEqual(payload["pane"], "w1:p1")
        self.assertEqual(self._prompts(calls), [["agent", "prompt", "w1:p1", "hello", "--require-idle"]])
        self.assertEqual(self._waits(calls), [])

    def test_busy_pane_is_waited_on_with_a_status_event_wait(self) -> None:
        code, payload, calls, sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi"], statuses=("working", "blocked", "done")
        )
        self.assertEqual(code, 0)
        self.assertEqual(payload["result"], "sent")
        waits = self._waits(calls)
        self.assertEqual(len(waits), 2)
        self.assertEqual(waits[0][:3], ["agent", "wait", "w1:p1"])
        self.assertEqual(waits[0][3:9], ["--until", "idle", "--until", "done", "--until", "unknown"])
        self.assertLessEqual(int(waits[0][waits[0].index("--timeout") + 1]), 30_000)
        sleep.assert_not_called()
        # Nothing is typed while the pane is busy.
        self.assertEqual(calls.index(self._prompts(calls)[0]), len(calls) - 1)

    def test_to_is_an_alias_of_pane(self) -> None:
        code, payload, calls, _sleep, _err = self._run(["turn-notify", "--to", "worker", "--text", "hi"])
        self.assertEqual(code, 0)
        self.assertEqual(self._prompts(calls), [["agent", "prompt", "w1:p1", "hi", "--require-idle"]])
        self.assertEqual(turns.extract_turn_notify_argv(["turn-notify", "--to", "w1:p1", "--text", "x"])["pane"], "w1:p1")
        self.assertIs(turns.extract_turn_notify_argv(["turn-notify", "--to", "w1:p1", "--text", "x"])["skip_blocked"], False)

    def test_skip_blocked_does_not_wait_for_a_blocked_pane(self) -> None:
        code, payload, calls, sleep, err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi", "--skip-blocked"], statuses=("blocked", "idle")
        )
        self.assertEqual(code, 2)
        self.assertEqual(payload["result"], "not_sent")
        self.assertTrue(payload["reason"].startswith("agent_blocked"), payload)
        self.assertEqual(self._prompts(calls), [])
        self.assertEqual(self._waits(calls), [])
        sleep.assert_not_called()
        self.assertIn("agent_blocked", err)

    def test_skip_blocked_stops_when_a_working_pane_turns_blocked(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi", "--skip-blocked"],
            statuses=("working", "blocked", "idle"),
        )
        self.assertEqual(code, 2)
        self.assertTrue(payload["reason"].startswith("agent_blocked"), payload)
        waits = self._waits(calls)
        self.assertEqual(len(waits), 1)
        until = [waits[0][i + 1] for i, v in enumerate(waits[0]) if v == "--until"]
        self.assertIn("blocked", until)  # woken when it turns blocked
        self.assertEqual(self._prompts(calls), [])

    def test_skip_blocked_still_waits_for_working_and_sends(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi", "--skip-blocked"], statuses=("working", "idle")
        )
        self.assertEqual(code, 0)
        self.assertEqual(payload["result"], "sent")
        self.assertEqual(len(self._prompts(calls)), 1)

    def test_skip_blocked_does_not_retry_a_blocked_refusal(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi", "--skip-blocked"],
            statuses=("idle",),
            prompt_results=(self._err("agent_blocked"), None),
        )
        self.assertEqual(code, 2)
        self.assertTrue(payload["reason"].startswith("agent_blocked"), payload)
        self.assertEqual(len(self._prompts(calls)), 1)

    def test_default_still_waits_for_a_blocked_pane(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi"], statuses=("blocked", "idle")
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(self._waits(calls)), 1)

    def test_pane_that_stays_busy_is_not_sent(self) -> None:
        code, payload, calls, _sleep, err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi", "--wait-min", "0"], statuses=("working",)
        )
        self.assertEqual(code, 2)
        self.assertEqual(payload["result"], "not_sent")
        self.assertEqual(self._prompts(calls), [])
        self.assertIn("working", err)

    def test_raced_refusal_waits_again_then_sends(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi"],
            statuses=("idle", "working", "idle"),
            prompt_results=(self._err("agent_not_idle"), None),
        )
        self.assertEqual(code, 0)
        self.assertEqual(payload["result"], "sent")
        self.assertEqual(len(self._prompts(calls)), 2)
        self.assertEqual(len(self._waits(calls)), 1)

    def test_capability_refusal_is_not_sent(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi"],
            prompt_results=(self._err("capability_unavailable"),),
        )
        self.assertEqual(code, 2)
        self.assertEqual(payload["result"], "not_sent")
        self.assertEqual(len(self._prompts(calls)), 1)

    def test_other_prompt_failure_is_delivery_unknown_and_not_resent(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi"],
            prompt_results=(self._err("internal"),),
        )
        self.assertEqual(code, 3)
        self.assertEqual(payload["result"], "delivery_unknown")
        self.assertEqual(len(self._prompts(calls)), 1)

    def test_missing_pane_is_not_sent(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "nobody", "--text", "hi"], statuses=("missing",)
        )
        self.assertEqual(code, 2)
        self.assertEqual(payload["result"], "not_sent")
        self.assertEqual(self._prompts(calls), [])

    def test_wait_failure_falls_back_to_a_fixed_sleep(self) -> None:
        code, payload, calls, sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi"],
            statuses=("working", "idle"),
            wait_error=self._err("unknown_command"),
        )
        self.assertEqual(code, 0)
        self.assertEqual(payload["result"], "sent")
        self.assertEqual(len(self._waits(calls)), 1)
        sleep.assert_called()

    def test_text_file_and_empty_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            note = Path(tmp) / "note.md"
            note.write_text("from file\n", encoding="utf-8")
            code, _payload, calls, _sleep, _err = self._run(
                ["turn-notify", "--pane", "w1:p1", "--text-file", str(note)]
            )
            self.assertEqual(code, 0)
            self.assertEqual(self._prompts(calls)[0][3], "from file")
            (Path(tmp) / "empty.md").write_text("  \n", encoding="utf-8")
            code, payload, calls, _sleep, _err = self._run(
                ["turn-notify", "--pane", "w1:p1", "--text-file", str(Path(tmp) / "empty.md")]
            )
            self.assertEqual(code, 2)
            self.assertEqual(payload["result"], "not_sent")
            self.assertEqual(self._prompts(calls), [])

    def test_bad_arguments_and_help(self) -> None:
        code, payload, calls, _sleep, _err = self._run(["turn-notify", "--pane", "w1:p1"])
        self.assertEqual(code, 2)
        self.assertEqual(payload["result"], "not_sent")
        self.assertEqual(calls, [])
        code, _payload, calls, _sleep, _err = self._run(["turn-notify", "-h"])
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])

    def test_blocked_refusal_also_waits_again(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi"],
            prompt_results=(self._err("agent_blocked"), None),
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(self._prompts(calls)), 2)

    def test_refusal_after_the_deadline_is_not_sent(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi", "--wait-min", "0"],
            prompt_results=(self._err("agent_not_idle"), None),
        )
        self.assertEqual(code, 2)
        self.assertEqual(payload["result"], "not_sent")
        self.assertEqual(len(self._prompts(calls)), 1)

    def test_pane_gone_at_send_is_not_sent(self) -> None:
        code, payload, _calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi"],
            prompt_results=(self._err("agent_not_found"),),
        )
        self.assertEqual(code, 2)
        self.assertEqual(payload["result"], "not_sent")

    def test_os_error_at_send_is_delivery_unknown(self) -> None:
        code, payload, _calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi"],
            prompt_results=(OSError("broken pipe"),),
        )
        self.assertEqual(code, 3)
        self.assertEqual(payload["result"], "delivery_unknown")

    def test_missing_herdr_is_not_sent(self) -> None:
        code, payload, _calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi"],
            prompt_results=(FileNotFoundError("herdr"),),
        )
        self.assertEqual(code, 2)
        self.assertEqual(payload["result"], "not_sent")

    def test_unknown_status_is_not_sent(self) -> None:
        code, payload, calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi"], statuses=("working", "unknown")
        )
        self.assertEqual(code, 2)
        self.assertEqual(payload["result"], "not_sent")
        self.assertEqual(self._prompts(calls), [])

    def test_wait_gets_a_client_side_time_limit(self) -> None:
        self._run(["turn-notify", "--pane", "w1:p1", "--text", "hi"], statuses=("working", "idle"))
        self.assertEqual(self.waited_timeouts, [30.0 + turns.ASK_EVENT_WAIT_GRACE_S])

    def test_interrupt_after_prompt_reports_delivery_unknown(self) -> None:
        code, payload, _calls, _sleep, _err = self._run(
            ["turn-notify", "--pane", "w1:p1", "--text", "hi"],
            prompt_results=(KeyboardInterrupt(),),
        )
        self.assertEqual(code, 3)
        self.assertEqual(payload["result"], "delivery_unknown")

    def test_crlf_text_file_is_trimmed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            note = Path(tmp) / "note.md"
            note.write_bytes("line\r\n".encode("utf-8"))
            _code, _payload, calls, _sleep, _err = self._run(
                ["turn-notify", "--pane", "w1:p1", "--text-file", str(note)]
            )
        self.assertEqual(self._prompts(calls)[0][3], "line")

    def test_settle_wait_without_pane_id_just_sleeps(self) -> None:
        with mock.patch.object(turns, "herdr_run") as run, mock.patch.object(turns.time, "sleep") as sleep:
            turns.wait_agent_settle_event("herdr", None, 5.0, poll_seconds=1.0)
        run.assert_not_called()
        sleep.assert_called_once_with(1.0)
