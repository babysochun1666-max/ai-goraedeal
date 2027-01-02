#!/usr/bin/env python3
"""Fail-closed test result gate for AG-005.

Guarantees that missing results, invalid JSON, 0 tests, count mismatches,
runtime errors, non-zero exit codes, all-skipped suites, or commit mismatches
can NEVER be reported as PASS. Also enforces execution_mode labeling so
scripted verification is clearly separated from live AI collaboration.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

VALID_EXECUTION_MODES = frozenset({"SCRIPT_ONLY"})
REQUIRED_FIELDS = (
    "task_id",
    "execution_mode",
    "target_commit",
    "exit_code",
    "total",
    "passed",
    "failed",
    "errors",
    "skipped",
    "status",
    "results",
)


@dataclass
class GateVerdict:
    verdict: str  # PASS | FAIL | ERROR
    ok: bool
    reasons: list[str] = field(default_factory=list)
    execution_mode: str = "UNKNOWN"
    task_id: str = ""
    target_commit: str = ""
    total: int = 0
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    exit_code: Optional[int] = None
    result_sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def evaluate_result_data(
    data: Any,
    *,
    expected_commit: Optional[str] = None,
    expected_task_id: Optional[str] = None,
    min_tests: int = 1,
    result_sha256: str = "",
) -> GateVerdict:
    if not isinstance(data, dict):
        return GateVerdict(
            verdict="ERROR",
            ok=False,
            reasons=["INVALID_RESULT_JSON:root_not_object"],
            result_sha256=result_sha256,
        )

    reasons: list[str] = []
    missing = [k for k in REQUIRED_FIELDS if k not in data]
    if missing:
        return GateVerdict(
            verdict="FAIL",
            ok=False,
            reasons=[f"SCHEMA_ERROR:missing_fields:{','.join(missing)}"],
            task_id=str(data.get("task_id", "")),
            execution_mode=str(data.get("execution_mode", "UNKNOWN")),
            target_commit=str(data.get("target_commit", "")),
            result_sha256=result_sha256,
        )

    task_id = str(data["task_id"]).strip()
    execution_mode = str(data["execution_mode"]).strip()
    target_commit = str(data["target_commit"]).strip().lower()
    claimed_status = str(data["status"]).strip().upper()
    results = data["results"]

    if execution_mode not in VALID_EXECUTION_MODES:
        reasons.append(f"INVALID_EXECUTION_MODE:{execution_mode}")

    for int_field in ("exit_code", "total", "passed", "failed", "errors", "skipped"):
        if not _is_strict_int(data[int_field]):
            reasons.append(f"SCHEMA_ERROR:{int_field}_not_int")

    if reasons:
        return GateVerdict(
            verdict="FAIL",
            ok=False,
            reasons=reasons,
            execution_mode=execution_mode,
            task_id=task_id,
            target_commit=target_commit,
            result_sha256=result_sha256,
        )

    exit_code: int = data["exit_code"]
    total: int = data["total"]
    passed: int = data["passed"]
    failed: int = data["failed"]
    errors: int = data["errors"]
    skipped: int = data["skipped"]

    if not isinstance(results, list):
        reasons.append("SCHEMA_ERROR:results_not_list")
    else:
        if len(results) != total:
            reasons.append(f"COUNT_MISMATCH:len_results={len(results)}!=total={total}")
        obs_passed = obs_failed = obs_errors = obs_skipped = 0
        for idx, item in enumerate(results):
            if not isinstance(item, dict):
                reasons.append(f"SCHEMA_ERROR:result_item_{idx}_not_object")
                continue
            outcome = str(item.get("outcome", "")).upper()
            if outcome == "PASS":
                obs_passed += 1
            elif outcome == "FAIL":
                obs_failed += 1
            elif outcome == "ERROR":
                obs_errors += 1
            elif outcome == "SKIP":
                obs_skipped += 1
            else:
                reasons.append(f"SCHEMA_ERROR:result_item_{idx}_invalid_outcome")
        if (obs_passed, obs_failed, obs_errors, obs_skipped) != (
            passed,
            failed,
            errors,
            skipped,
        ):
            reasons.append(
                f"COUNT_MISMATCH:observed=({obs_passed},{obs_failed},{obs_errors},{obs_skipped})!=declared=({passed},{failed},{errors},{skipped})"
            )

    if any(x < 0 for x in (total, passed, failed, errors, skipped)):
        reasons.append("COUNT_MISMATCH:negative_count")
    if passed + failed + errors + skipped != total:
        reasons.append("COUNT_MISMATCH:sum_neq_total")
    if total == 0 or total < min_tests:
        reasons.append(f"ZERO_TESTS:total={total}<min_tests={min_tests}")
    if skipped:
        reasons.append("SKIPPED_TESTS")
    if min_tests == 10 and isinstance(results, list):
        required = {f"[{view}] {name}" for view in ("pc", "mobile") for name in (
            "category_sheet_initial_13_groups_96_items", "trim_search_ganpan_3_results",
            "clear_restores_96_items", "no_horizontal_overflow", "zero_console_js_network_errors",
        )}
        observed = [str(r.get("name", "")) for r in results if isinstance(r, dict)]
        if len(observed) != len(required) or set(observed) != required:
            reasons.append("INCOMPLETE_PC_MOBILE_COVERAGE")
    if total > 0 and skipped == total:
        reasons.append("ALL_SKIPPED:no_test_executed")
    if total > 0 and passed == 0 and failed == 0 and errors == 0:
        reasons.append("NO_PASSING_TESTS")
    if exit_code != 0:
        reasons.append(f"NONZERO_EXIT:exit_code={exit_code}")
    if errors > 0:
        reasons.append(f"RUNTIME_ERRORS:errors={errors}")
    if failed > 0:
        reasons.append(f"TEST_FAILURES:failed={failed}")
    if claimed_status != "PASS":
        reasons.append(f"CLAIMED_STATUS_NOT_PASS:{claimed_status}")
    if expected_task_id and task_id.upper() != expected_task_id.strip().upper():
        reasons.append(f"TASK_ID_MISMATCH:got={task_id}!=expected={expected_task_id}")
    if expected_commit:
        exp = expected_commit.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{40}", target_commit) or target_commit != exp:
            reasons.append(f"COMMIT_MISMATCH:got={target_commit}!=expected={exp}")

    ok = len(reasons) == 0
    return GateVerdict(
        verdict="PASS" if ok else "FAIL",
        ok=ok,
        reasons=reasons,
        execution_mode=execution_mode,
        task_id=task_id,
        target_commit=target_commit,
        total=total,
        passed=passed,
        failed=failed,
        errors=errors,
        skipped=skipped,
        exit_code=exit_code,
        result_sha256=result_sha256,
    )


def evaluate_result_file(
    result_path: Path,
    *,
    expected_commit: Optional[str] = None,
    expected_task_id: Optional[str] = None,
    min_tests: int = 1,
) -> GateVerdict:
    if not result_path.exists() or not result_path.is_file():
        return GateVerdict(
            verdict="ERROR",
            ok=False,
            reasons=[f"MISSING_RESULT:{result_path.name}"],
        )
    raw = result_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if not raw.strip():
        return GateVerdict(
            verdict="ERROR",
            ok=False,
            reasons=["EMPTY_RESULT_FILE"],
            result_sha256=digest,
        )
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return GateVerdict(
            verdict="ERROR",
            ok=False,
            reasons=[f"INVALID_RESULT_JSON:{exc}"],
            result_sha256=digest,
        )
    return evaluate_result_data(
        data,
        expected_commit=expected_commit,
        expected_task_id=expected_task_id,
        min_tests=min_tests,
        result_sha256=digest,
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fail-closed AG-005 QA result gate.")
    parser.add_argument("--result-path", required=True)
    parser.add_argument("--expected-commit", default=None)
    parser.add_argument("--expected-task-id", default=None)
    parser.add_argument("--min-tests", type=int, default=1)
    parser.add_argument("--verdict-out", default=None)
    args = parser.parse_args(argv)

    verdict = evaluate_result_file(
        Path(args.result_path),
        expected_commit=args.expected_commit,
        expected_task_id=args.expected_task_id,
        min_tests=args.min_tests,
    )
    payload = json.dumps(verdict.to_dict(), ensure_ascii=False, indent=2)
    if args.verdict_out:
        Path(args.verdict_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.verdict_out).write_text(payload + "\n", encoding="utf-8")
    print(payload)
    if verdict.verdict == "PASS":
        return 0
    if verdict.verdict == "ERROR":
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
