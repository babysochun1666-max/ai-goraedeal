"""Comprehensive stdlib unit & fault-injection tests for AG-005."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from scripts.ag005.check_ai_compat import (  # noqa: E402
    check_settings_provider,
    run_api_probe,
    run_cli_probe,
    run_dry_run,
    validate_model_free_tier,
)
from scripts.ag005.loop_dedup_guard import (  # noqa: E402
    compute_idempotency_key,
    evaluate_comments,
    format_idempotency_marker,
)
from scripts.ag005.render_report import render_report  # noqa: E402
from scripts.ag005.result_gate import evaluate_result_data, evaluate_result_file  # noqa: E402
from scripts.ag005.retry_runner import (  # noqa: E402
    CircuitBreaker,
    NonRetryableError,
    RetryableError,
    classify_http_status,
    run_with_retry,
)
from scripts.ag005.schedule_poller import pick_next_task  # noqa: E402
from scripts.ag005.secret_scan import scan_text  # noqa: E402
from scripts.ag005.task_guard import evaluate_event  # noqa: E402
from scripts.ag005.validate_workflows import lint_workflow  # noqa: E402

DEV_SHA = "1e071a99c4fc41acb4b23a3f7f9eb8a726a9091b"


def _issue_comment_event(
    body: str,
    *,
    action: str = "created",
    login: str = "babysochun1666-max",
    user_type: str = "User",
    association: str = "OWNER",
    issue_number: int = 1,
    comment_id: int = 1001,
    is_pr: bool = False,
) -> dict:
    return {
        "action": action,
        "issue": {
            "number": issue_number,
            "pull_request": {"url": "https://example.invalid"} if is_pr else None,
        },
        "comment": {
            "id": comment_id,
            "body": body,
            "author_association": association,
            "user": {"login": login, "type": user_type},
        },
    }


class TestTaskGuard(unittest.TestCase):
    def test_accepts_direct_korean_header_assignment(self) -> None:
        body = (
            "[AG-005 / AI고래딜 부사장 GPT → 기술검증본부장 Antigravity]\n"
            f"대상 브랜치: dev\n대상 커밋: {DEV_SHA[:10]}\n모드: verify\n"
        )
        res = evaluate_event("issue_comment", _issue_comment_event(body), repo_dir=str(REPO_ROOT))
        self.assertTrue(res.accepted, res.reason)
        self.assertEqual(res.task_id, "AG-005")
        self.assertEqual(res.target_commit, DEV_SHA)
        self.assertEqual(res.target_branch, "dev")
        self.assertTrue(res.dry_run)

    def test_short_fields_must_be_unambiguous_and_on_branch(self) -> None:
        body = f"[AG-005 / GPT → Antigravity]\nbranch: dev\ncommit: {DEV_SHA}\n"
        def check(text):
            return evaluate_event("issue_comment", _issue_comment_event(text), repo_dir=str(REPO_ROOT))
        self.assertTrue(check(body).accepted)
        self.assertFalse(check(body + "target_branch: main").accepted)
        self.assertFalse(check(body + "recipient: Pickle").accepted)
        self.assertFalse(check(body.replace("branch: dev", "branch: feat/nonexistent-ag005")).accepted)

    def test_accepts_json_directive_block(self) -> None:
        body = (
            '<!-- ag-task: {"task_id":"AG-006","sender":"GPT","recipient":"Antigravity",'
            f'"target_commit":"{DEV_SHA}","target_branch":"dev","mode":"qa-smoke"}} -->\n'
            "지시 본문"
        )
        res = evaluate_event("issue_comment", _issue_comment_event(body), repo_dir=str(REPO_ROOT))
        self.assertTrue(res.accepted, res.reason)
        self.assertEqual(res.task_id, "AG-006")
        self.assertEqual(res.mode, "qa-smoke")

    def test_rejects_real_pickle_and_claude_comments_from_issue1(self) -> None:
        samples = [
            f"[AG-004 / GPT → Pickle] 다음 정기 예약 실행 시...\n대상 커밋: {DEV_SHA}\n대상 브랜치: dev",
            f"[AG-003 / GPT → Claude → Pickle] 리뷰 요청\n대상 커밋: {DEV_SHA}\n대상 브랜치: dev",
            f"[AG-001 / 개발팀 업무 배정]\nClaude: ...\nPickle: ...\n대상 커밋: {DEV_SHA}\n대상 브랜치: dev",
            "[AG-004 / 플랫폼개발팀장 자동 실행 보고]\n■ 업무 ID: AG-004",
            f"[AG-005 / GPT → Antigravity, Pickle]\n대상 커밋: {DEV_SHA}\n대상 브랜치: dev",
        ]
        for body in samples:
            res = evaluate_event("issue_comment", _issue_comment_event(body))
            self.assertFalse(res.accepted, f"Should reject: {body}")

    def test_rejects_missing_target_commit_and_main_branch(self) -> None:
        no_sha = "[AG-005 / GPT → Antigravity]\n대상 브랜치: dev\n"
        self.assertEqual(
            evaluate_event("issue_comment", _issue_comment_event(no_sha)).reason,
            "invalid_or_missing_target_commit",
        )
        main_target = f"[AG-005 / GPT → Antigravity]\n대상 브랜치: main\n대상 커밋: {DEV_SHA}\n"
        self.assertEqual(
            evaluate_event("issue_comment", _issue_comment_event(main_target)).reason,
            "target_branch_missing_or_forbidden",
        )

    def test_rejects_nonexistent_commit_in_git(self) -> None:
        body = "[AG-005 / GPT → Antigravity]\n대상 브랜치: dev\n대상 커밋: deadbeefdeadbeef\n"
        res = evaluate_event("issue_comment", _issue_comment_event(body), repo_dir=str(REPO_ROOT))
        self.assertFalse(res.accepted)
        self.assertEqual(res.reason, "target_commit_not_found")

    def test_rejects_bot_self_comment_edited_pr_unauthorized_sender_and_hop(self) -> None:
        valid = f"[AG-005 / GPT → Antigravity]\n대상 브랜치: dev\n대상 커밋: {DEV_SHA}\n"
        self.assertEqual(
            evaluate_event("issue_comment", _issue_comment_event(valid, user_type="Bot")).reason,
            "bot_actor_blocked",
        )
        self.assertEqual(
            evaluate_event(
                "issue_comment", _issue_comment_event(f"<!-- ag005-bot-report: AG-005 -->\n{valid}")
            ).reason,
            "self_or_agent_report_blocked",
        )
        self.assertEqual(
            evaluate_event("issue_comment", _issue_comment_event(valid, action="edited")).reason,
            "unsupported_action:edited",
        )
        self.assertEqual(
            evaluate_event("issue_comment", _issue_comment_event(valid, is_pr=True)).reason,
            "pr_comment_ignored_for_issue_queue",
        )
        self.assertEqual(
            evaluate_event(
                "issue_comment", _issue_comment_event(valid, login="random-stranger")
            ).reason,
            "author_login_not_allowed",
        )
        self.assertEqual(
            evaluate_event(
                "issue_comment", _issue_comment_event(valid, association="NONE")
            ).reason,
            "author_association_not_allowed",
        )
        self.assertEqual(
            evaluate_event(
                "issue_comment",
                _issue_comment_event(valid.replace("GPT", "UnknownBot")),
            ).reason,
            "sender_not_allowed",
        )
        self.assertEqual(
            evaluate_event(
                "issue_comment", _issue_comment_event(valid + "hop_count: 5\n")
            ).reason,
            "hop_count_exceeded",
        )

    def test_workflow_dispatch_and_schedule_guards(self) -> None:
        wd = {
            "inputs": {
                "task_id": "AG-005",
                "sender": "GPT",
                "recipient": "Antigravity",
                "target_commit": DEV_SHA,
                "target_branch": "dev",
                "issue_number": "1",
                "mode": "verify",
                "dry_run": True,
            },
            "sender": {"login": "babysochun1666-max", "type": "User"},
        }
        res = evaluate_event("workflow_dispatch", wd, repo_dir=str(REPO_ROOT))
        self.assertTrue(res.accepted, res.reason)
        sched = evaluate_event("schedule", {})
        self.assertFalse(sched.accepted)
        self.assertEqual(sched.reason, "schedule_requires_polled_comment_evaluation")


class TestLoopAndDedupGuard(unittest.TestCase):
    def test_blocks_duplicate_execution_and_allows_force_rerun(self) -> None:
        repo = "babysochun1666-max/ai-goraedeal"
        key = compute_idempotency_key("AG-005", DEV_SHA, "verify", repo)
        marker = format_idempotency_marker(key, "AG-005", DEV_SHA)
        now = datetime(2027, 1, 2, 0, 0, tzinfo=timezone.utc)
        comments = [
            {"id": 10, "user": {"login": "github-actions[bot]", "type": "Bot"}, "created_at": (now - timedelta(minutes=10)).isoformat(), "body": f"{marker}\n[AG-005] done"}
        ]
        d1 = evaluate_comments(
            comments=comments, task_id="AG-005", target_commit=DEV_SHA, mode="verify", repo=repo, now=now
        )
        self.assertFalse(d1.allow)
        self.assertEqual(d1.reason, "duplicate_execution_blocked")

        d2 = evaluate_comments(
            comments=comments,
            task_id="AG-005",
            target_commit=DEV_SHA,
            mode="verify",
            repo=repo,
            force_rerun=True,
            now=now,
        )
        self.assertTrue(d2.allow)
        self.assertEqual(d2.reason, "allowed_force_rerun")

    def test_untrusted_marker_does_not_consume_task(self) -> None:
        repo = "babysochun1666-max/ai-goraedeal"
        key = compute_idempotency_key("AG-005", DEV_SHA, "verify", repo)
        fake = {"user": {"login": "someone", "type": "User"},
                "body": format_idempotency_marker(key, "AG-005", DEV_SHA)}
        self.assertTrue(evaluate_comments(comments=[fake], task_id="AG-005", target_commit=DEV_SHA,
                                          mode="verify", repo=repo).allow)

    def test_dry_run_cannot_block_scheduled_work(self) -> None:
        body = f"[AG-005 / GPT → Antigravity]\nbranch: dev\ncommit: {DEV_SHA}"
        first = _issue_comment_event(body)["comment"]
        other = dict(first, id=200, body=body.replace("AG-005", "AG-006") + "\ndry_run: false")
        result = pick_next_task(comments=[first, other], issue_number=1, repo="test")
        self.assertEqual(result["task"]["task_id"], "AG-006")

    def test_blocks_hourly_rate_and_max_runs_even_on_force_rerun(self) -> None:
        repo = "babysochun1666-max/ai-goraedeal"
        now = datetime(2027, 1, 2, 0, 0, tzinfo=timezone.utc)
        comments = []
        for i in range(5):
            key = compute_idempotency_key(f"AG-01{i}", DEV_SHA, "verify", repo)
            marker = format_idempotency_marker(key, f"AG-01{i}", DEV_SHA)
            comments.append(
                {
                    "id": i + 1, "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "created_at": (now - timedelta(minutes=i + 1)).isoformat(),
                    "body": f"<!-- ag005-bot-report: AG-01{i} -->\n{marker}",
                }
            )
        d = evaluate_comments(
            comments=comments,
            task_id="AG-099",
            target_commit=DEV_SHA,
            mode="verify",
            repo=repo,
            force_rerun=True,
            now=now,
        )
        self.assertFalse(d.allow)
        self.assertEqual(d.reason, "loop_guard_hourly_rate_limit")

        key5 = compute_idempotency_key("AG-005", DEV_SHA, "verify", repo)
        m5 = format_idempotency_marker(key5, "AG-005", DEV_SHA)
        many_same = [
            {"id": i, "user": {"login": "github-actions[bot]", "type": "Bot"}, "created_at": (now - timedelta(hours=3 + i)).isoformat(), "body": m5}
            for i in range(3)
        ]
        d_same = evaluate_comments(
            comments=many_same,
            task_id="AG-005",
            target_commit=DEV_SHA,
            mode="verify",
            repo=repo,
            force_rerun=True,
            now=now,
        )
        self.assertFalse(d_same.allow)
        self.assertEqual(d_same.reason, "loop_guard_max_runs_per_task")

    def test_schedule_poller_skips_completed_and_picks_next_fifo(self) -> None:
        repo = "babysochun1666-max/ai-goraedeal"
        key_done = compute_idempotency_key("AG-005", DEV_SHA, "verify", repo)
        marker_done = format_idempotency_marker(key_done, "AG-005", DEV_SHA)
        comments = [
            {
                "id": 1,
                "created_at": "2027-01-01T10:00:00Z",
                "author_association": "OWNER",
                "user": {"login": "babysochun1666-max", "type": "User"},
                "body": f"[AG-004 / GPT → Pickle]\n대상 브랜치: dev\n대상 커밋: {DEV_SHA}",
            },
            {
                "id": 2,
                "created_at": "2027-01-01T10:05:00Z",
                "author_association": "OWNER",
                "user": {"login": "babysochun1666-max", "type": "User"},
                "body": f"[AG-005 / GPT → Antigravity]\n대상 브랜치: dev\n대상 커밋: {DEV_SHA}\ndry_run: false",
            },
            {
                "id": 3,
                "created_at": "2027-01-01T10:06:00Z",
                "author_association": "NONE",
                "user": {"login": "github-actions[bot]", "type": "Bot"},
                "body": f"<!-- ag005-bot-report: AG-005 -->\n{marker_done}",
            },
            {
                "id": 4,
                "created_at": "2027-01-01T10:10:00Z",
                "author_association": "OWNER",
                "user": {"login": "babysochun1666-max", "type": "User"},
                "body": f"[AG-006 / GPT → Antigravity]\n대상 브랜치: dev\n대상 커밋: {DEV_SHA}\ndry_run: false",
            },
        ]
        res = pick_next_task(comments=comments, issue_number=1, repo=repo)
        self.assertTrue(res["found"])
        self.assertEqual(res["task"]["task_id"], "AG-006")


class TestResultGate(unittest.TestCase):
    def _valid(self) -> dict:
        return {
            "task_id": "AG-005",
            "execution_mode": "SCRIPT_ONLY",
            "target_commit": DEV_SHA,
            "exit_code": 0,
            "total": 2,
            "passed": 2,
            "failed": 0,
            "errors": 0,
            "skipped": 0,
            "status": "PASS",
            "results": [
                {"name": "t1", "outcome": "PASS"},
                {"name": "t2", "outcome": "PASS"},
            ],
        }

    def test_rejects_prefix_partial_skip_and_false_live_status(self) -> None:
        for update in ({"target_commit": DEV_SHA[:1]}, {"execution_mode": "AI_LIVE"},
                       {"passed": 1, "skipped": 1, "results": [{"outcome":"PASS"}, {"outcome":"SKIP"}]}):
            self.assertFalse(evaluate_result_data(dict(self._valid(), **update), expected_commit=DEV_SHA).ok)

    def test_smoke_requires_five_different_checks_per_view(self) -> None:
        cases = [{"name": f"[{view}] {n}", "outcome": "PASS"} for view in ("pc", "mobile") for n in
                 ("category_sheet_initial_13_groups_96_items", "trim_search_ganpan_3_results",
                  "clear_restores_96_items", "no_horizontal_overflow", "zero_console_js_network_errors")]
        sample = dict(self._valid(), total=10, passed=10, results=cases)
        self.assertTrue(evaluate_result_data(sample, min_tests=10).ok)
        cases[9] = cases[0]
        self.assertFalse(evaluate_result_data(sample, min_tests=10).ok)

    def test_accepts_strict_pass(self) -> None:
        v = evaluate_result_data(self._valid(), expected_commit=DEV_SHA, expected_task_id="AG-005")
        self.assertTrue(v.ok)
        self.assertEqual(v.verdict, "PASS")

    def test_rejects_missing_empty_and_corrupt_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "missing.json"
            self.assertEqual(evaluate_result_file(missing).verdict, "ERROR")
            empty = Path(td) / "empty.json"
            empty.write_text("", encoding="utf-8")
            self.assertEqual(evaluate_result_file(empty).verdict, "ERROR")
            bad = Path(td) / "bad.json"
            bad.write_text("{not-json", encoding="utf-8")
            self.assertEqual(evaluate_result_file(bad).verdict, "ERROR")

    def test_rejects_zero_tests_errors_nonzero_exit_mismatch_all_skip(self) -> None:
        z = self._valid()
        z.update({"total": 0, "passed": 0, "results": []})
        self.assertIn("ZERO_TESTS:total=0<min_tests=1", evaluate_result_data(z).reasons)

        err = self._valid()
        err.update({"errors": 1, "passed": 1, "results": [{"name": "a", "outcome": "PASS"}, {"name": "b", "outcome": "ERROR"}]})
        self.assertFalse(evaluate_result_data(err).ok)

        nz = self._valid()
        nz["exit_code"] = 1
        self.assertIn("NONZERO_EXIT:exit_code=1", evaluate_result_data(nz).reasons)

        sk = self._valid()
        sk.update({"passed": 0, "skipped": 2, "results": [{"name": "a", "outcome": "SKIP"}, {"name": "b", "outcome": "SKIP"}]})
        self.assertIn("ALL_SKIPPED:no_test_executed", evaluate_result_data(sk).reasons)

        mm = self._valid()
        mm["passed"] = 3
        self.assertFalse(evaluate_result_data(mm).ok)

        bad_sha = self._valid()
        self.assertFalse(evaluate_result_data(bad_sha, expected_commit="abcdef123456").ok)


class TestRetryAndCircuitBreaker(unittest.TestCase):
    def test_retries_transient_error_then_succeeds(self) -> None:
        state = {"n": 0}
        sleeps: list[float] = []

        def flaky() -> str:
            state["n"] += 1
            if state["n"] < 3:
                raise RetryableError("rate limited", status_code=429)
            return "ok"

        val, rec = run_with_retry(flaky, max_retries=2, base_delay=1.0, sleep_fn=sleeps.append)
        self.assertTrue(rec.succeeded)
        self.assertEqual(val, "ok")
        self.assertEqual(rec.attempts, 3)
        self.assertEqual(sleeps, [1.0, 2.0])

    def test_does_not_retry_non_retryable_and_opens_circuit_breaker(self) -> None:
        self.assertEqual(classify_http_status(429), "retryable")
        self.assertEqual(classify_http_status(403), "non_retryable")
        breaker = CircuitBreaker(threshold=2)

        def forbidden() -> str:
            raise NonRetryableError("HTTP 403", status_code=403)

        _, r1 = run_with_retry(forbidden, max_retries=3, breaker=breaker)
        self.assertEqual(r1.attempts, 1)
        self.assertFalse(r1.halted_by_circuit)

        _, r2 = run_with_retry(forbidden, max_retries=3, breaker=breaker)
        self.assertEqual(r2.attempts, 1)
        self.assertTrue(r2.halted_by_circuit)

        _, r3 = run_with_retry(lambda: "should_not_run", breaker=breaker)
        self.assertEqual(r3.attempts, 0)
        self.assertTrue(r3.halted_by_circuit)


class TestSecretScanAiCompatAndWorkflows(unittest.TestCase):
    def test_secret_scan_detects_synthetic_tokens(self) -> None:
        fake_google = "AIza" + "X" * 35
        fake_ghp = "ghp_" + "a" * 36
        self.assertEqual(len(scan_text(f"leak={fake_google}")), 1)
        self.assertEqual(len(scan_text(f"tok={fake_ghp}")), 1)
        self.assertEqual(len(scan_text("safe public AG-005 report")), 0)

    def test_ai_compat_blocks_paid_models_and_missing_confirm(self) -> None:
        self.assertTrue(validate_model_free_tier("gemini-helium", surface="api")[0])
        self.assertTrue(validate_model_free_tier("gemini-4-hydrogen-medium", surface="cli")[0])
        self.assertFalse(validate_model_free_tier("gemini-4-carbon", surface="api")[0])
        self.assertFalse(validate_model_free_tier("gemini-4-neon-high", surface="cli")[0])
        self.assertFalse(validate_model_free_tier("gemini-4-argon", surface="api")[0])

        self.assertEqual(run_api_probe("gemini-4-carbon", confirm_free_tier=True)["status"], "BLOCKED")
        self.assertEqual(run_api_probe("gemini-helium", confirm_free_tier=False)["status"], "BLOCKED")
        self.assertEqual(run_cli_probe("gemini-helium-medium", confirm_free_tier=False)["status"], "BLOCKED")

        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "settings.json"
            sp.write_text(json.dumps({"modelProvider": "gemini"}), encoding="utf-8")
            self.assertTrue(check_settings_provider(sp)["ok"])
            dr = run_dry_run("gemini-helium", "gemini-helium-medium", sp)
            self.assertEqual(dr["live_compatibility_status"], "UNVERIFIED")
            self.assertEqual(dr["cost_usd"], 0)

    def test_render_report_labels_script_only_and_contains_marker(self) -> None:
        md = render_report(
            task_id="AG-005",
            target_commit=DEV_SHA,
            target_branch="dev",
            trigger_event="workflow_dispatch",
            verdict={
                "verdict": "PASS",
                "execution_mode": "SCRIPT_ONLY",
                "total": 10,
                "passed": 10,
                "failed": 0,
                "errors": 0,
                "skipped": 0,
                "reasons": [],
            },
            idempotency_marker="<!-- ag005-idempotency:0123456789abcdef task:AG-005 sha:1e071a9 -->",
        )
        self.assertIn("SCRIPT_ONLY", md)
        self.assertIn("ag005-bot-report: AG-005", md)
        self.assertEqual(scan_text(md), [])

    def test_workflows_pass_security_lint(self) -> None:
        wf_dir = REPO_ROOT / ".github" / "workflows"
        files = sorted(wf_dir.glob("*.yml"))
        self.assertGreaterEqual(len(files), 2)
        for wf in files:
            issues = lint_workflow(wf)
            self.assertEqual(issues, [], f"Workflow lint failed for {wf.name}: {issues}")

    def test_python_cli_syntax_via_compile(self) -> None:
        scripts = sorted((REPO_ROOT / "scripts" / "ag005").glob("*.py"))
        proc = subprocess.run(
            [sys.executable, "-m", "py_compile", *[str(p) for p in scripts]],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
