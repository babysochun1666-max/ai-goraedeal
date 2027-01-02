#!/usr/bin/env python3
"""Duplicate execution prevention and multi-layer infinite-loop blocker for AG-005."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

IDEMPOTENCY_MARKER_RE = re.compile(
    r"<!--\s*ag005-idempotency:([0-9a-f]{16})\s+task:([A-Z]+-\d+)\s+sha:([0-9a-f]{7,40})\s*-->"
)
BOT_REPORT_MARKER_RE = re.compile(r"<!--\s*ag005-bot-report:")


@dataclass
class DedupLoopDecision:
    allow: bool
    reason: str
    idempotency_key: str
    marker: str
    matching_comment_id: Optional[int] = None
    runs_for_task: int = 0
    bot_comments_in_window: int = 0
    bot_comments_in_day: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_idempotency_key(task_id: str, target_commit: str, mode: str, repo: str) -> str:
    raw = f"{task_id.strip().upper()}:{target_commit.strip().lower()}:{mode.strip().lower()}:{repo.strip().lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def format_idempotency_marker(key: str, task_id: str, target_commit: str) -> str:
    return f"<!-- ag005-idempotency:{key} task:{task_id.upper()} sha:{target_commit.lower()} -->"


def _parse_iso(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def evaluate_comments(
    *,
    comments: list[dict[str, Any]],
    task_id: str,
    target_commit: str,
    mode: str,
    repo: str,
    force_rerun: bool = False,
    max_runs_per_task: int = 3,
    max_bot_comments_per_hour: int = 5,
    max_bot_comments_per_day: int = 15,
    now: Optional[datetime] = None,
) -> DedupLoopDecision:
    now_dt = now or datetime.now(timezone.utc)
    hour_ago = now_dt - timedelta(hours=1)
    day_ago = now_dt - timedelta(days=1)

    key = compute_idempotency_key(task_id, target_commit, mode, repo)
    marker = format_idempotency_marker(key, task_id, target_commit)

    matching_comment_id: Optional[int] = None
    runs_for_task = 0
    bot_in_hour = 0
    bot_in_day = 0

    for c in comments:
        user = c.get("user") or {}
        if user.get("login") != "github-actions[bot]" or user.get("type") != "Bot":
            continue
        body = str(c.get("body") or "")
        created_at = _parse_iso(str(c.get("created_at") or ""))
        is_ag005_report = bool(
            BOT_REPORT_MARKER_RE.search(body) or IDEMPOTENCY_MARKER_RE.search(body)
        )
        if is_ag005_report:
            if created_at is not None:
                if created_at >= hour_ago:
                    bot_in_hour += 1
                if created_at >= day_ago:
                    bot_in_day += 1

        for m in IDEMPOTENCY_MARKER_RE.finditer(body):
            found_key, found_task, _found_sha = m.groups()
            if found_task.upper() == task_id.upper():
                runs_for_task += 1
            if found_key == key and matching_comment_id is None:
                matching_comment_id = int(c.get("id") or 0)

    # Hard sliding-window loop breaker applies EVEN when force_rerun is true
    if bot_in_hour >= max_bot_comments_per_hour:
        return DedupLoopDecision(
            allow=False,
            reason="loop_guard_hourly_rate_limit",
            idempotency_key=key,
            marker=marker,
            matching_comment_id=matching_comment_id,
            runs_for_task=runs_for_task,
            bot_comments_in_window=bot_in_hour,
            bot_comments_in_day=bot_in_day,
        )

    if bot_in_day >= max_bot_comments_per_day:
        return DedupLoopDecision(
            allow=False,
            reason="loop_guard_daily_rate_limit",
            idempotency_key=key,
            marker=marker,
            matching_comment_id=matching_comment_id,
            runs_for_task=runs_for_task,
            bot_comments_in_window=bot_in_hour,
            bot_comments_in_day=bot_in_day,
        )

    if runs_for_task >= max_runs_per_task:
        return DedupLoopDecision(
            allow=False,
            reason="loop_guard_max_runs_per_task",
            idempotency_key=key,
            marker=marker,
            matching_comment_id=matching_comment_id,
            runs_for_task=runs_for_task,
            bot_comments_in_window=bot_in_hour,
            bot_comments_in_day=bot_in_day,
        )

    if matching_comment_id is not None and not force_rerun:
        return DedupLoopDecision(
            allow=False,
            reason="duplicate_execution_blocked",
            idempotency_key=key,
            marker=marker,
            matching_comment_id=matching_comment_id,
            runs_for_task=runs_for_task,
            bot_comments_in_window=bot_in_hour,
            bot_comments_in_day=bot_in_day,
        )

    return DedupLoopDecision(
        allow=True,
        reason="allowed_force_rerun" if matching_comment_id is not None else "allowed",
        idempotency_key=key,
        marker=marker,
        matching_comment_id=matching_comment_id,
        runs_for_task=runs_for_task,
        bot_comments_in_window=bot_in_hour,
        bot_comments_in_day=bot_in_day,
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Check duplicates and loop limits on issue comments.")
    parser.add_argument("--comments-path", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--target-commit", required=True)
    parser.add_argument("--mode", default="verify")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--force-rerun", action="store_true")
    parser.add_argument("--max-runs-per-task", type=int, default=3)
    parser.add_argument("--max-per-hour", type=int, default=5)
    parser.add_argument("--max-per-day", type=int, default=15)
    parser.add_argument("--github-output", default=None)
    args = parser.parse_args(argv)

    with open(args.comments_path, "r", encoding="utf-8") as fh:
        comments = json.load(fh)
    if not isinstance(comments, list):
        print(json.dumps({"allow": False, "reason": "invalid_comments_json"}))
        return 2

    decision = evaluate_comments(
        comments=comments,
        task_id=args.task_id,
        target_commit=args.target_commit,
        mode=args.mode,
        repo=args.repo,
        force_rerun=args.force_rerun,
        max_runs_per_task=args.max_runs_per_task,
        max_bot_comments_per_hour=args.max_per_hour,
        max_bot_comments_per_day=args.max_per_day,
    )
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as fh:
            fh.write(f"allow={'true' if decision.allow else 'false'}\n")
            fh.write(f"reason={decision.reason}\n")
            fh.write(f"idempotency_key={decision.idempotency_key}\n")
            fh.write(f"marker={decision.marker}\n")
    print(json.dumps(decision.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
