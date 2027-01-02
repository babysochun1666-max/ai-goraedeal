#!/usr/bin/env python3
"""Select at most one unworked direct Antigravity task from Issue comments for schedule polling."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Optional

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ag005.loop_dedup_guard import evaluate_comments
from scripts.ag005.task_guard import (
    DEFAULT_ALLOWED_ISSUES,
    DEFAULT_ALLOWED_LOGINS,
    evaluate_event,
)


def pick_next_task(
    *,
    comments: list[dict[str, Any]],
    issue_number: int,
    repo: str,
    repo_dir: Optional[str] = None,
    allowed_logins: frozenset[str] = DEFAULT_ALLOWED_LOGINS,
    allowed_issues: frozenset[int] = DEFAULT_ALLOWED_ISSUES,
    default_dry_run: bool = True,
) -> dict[str, Any]:
    rejected: list[dict[str, Any]] = []
    # Walk oldest-to-newest so tasks are processed deterministically FIFO
    for comment in comments:
        fake_event = {
            "action": "created",
            "issue": {"number": issue_number, "pull_request": None},
            "comment": comment,
        }
        guard = evaluate_event(
            "issue_comment",
            fake_event,
            allowed_logins=allowed_logins,
            allowed_issues=allowed_issues,
            repo_dir=repo_dir,
            default_dry_run=default_dry_run,
        )
        if not guard.accepted:
            rejected.append({"comment_id": comment.get("id"), "reason": guard.reason})
            continue
        if guard.dry_run or (comment.get("updated_at") and comment["updated_at"] != comment.get("created_at")):
            rejected.append({"comment_id": comment.get("id"), "reason": "dry_run_or_edited"})
            continue
        dedup = evaluate_comments(
            comments=comments,
            task_id=guard.task_id,
            target_commit=guard.target_commit,
            mode=guard.mode,
            repo=repo,
            force_rerun=False,  # never replay an override on a timer
        )
        if not dedup.allow:
            rejected.append({"comment_id": comment.get("id"), "reason": dedup.reason})
            continue
        return {
            "found": True,
            "task": guard.to_dict(),
            "dedup": dedup.to_dict(),
            "rejected_count": len(rejected),
            "rejected": rejected,
        }

    return {
        "found": False,
        "task": None,
        "dedup": None,
        "rejected_count": len(rejected),
        "rejected": rejected,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Poll Issue comments for next AG-005 task.")
    parser.add_argument("--comments-path", required=True)
    parser.add_argument("--issue-number", type=int, default=1)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--repo-dir", default=None)
    parser.add_argument("--github-output", default=None)
    args = parser.parse_args(argv)

    comments = json.loads(Path(args.comments_path).read_text(encoding="utf-8"))
    if not isinstance(comments, list):
        print(json.dumps({"found": False, "reason": "invalid_comments_json"}))
        return 2

    res = pick_next_task(
        comments=comments,
        issue_number=args.issue_number,
        repo=args.repo,
        repo_dir=args.repo_dir,
    )
    if args.github_output:
        task = res["task"] or {}
        dedup = res["dedup"] or {}
        lines = [
            f"accepted={'true' if res['found'] else 'false'}",
            f"reason={'polled_task_found' if res['found'] else 'no_pending_task'}",
            f"task_id={task.get('task_id', '')}",
            f"sender={task.get('sender', '')}",
            f"recipient={task.get('recipient', '')}",
            f"target_commit={task.get('target_commit', '')}",
            f"target_branch={task.get('target_branch', '')}",
            f"issue_number={task.get('issue_number', args.issue_number)}",
            f"comment_id={task.get('comment_id', 0)}",
            f"mode={task.get('mode', 'verify')}",
            f"hop_count={task.get('hop_count', 0)}",
            f"force_rerun={'true' if task.get('force_rerun') else 'false'}",
            f"dry_run={'true' if task.get('dry_run', True) else 'false'}",
            f"run_ai_probe={'true' if task.get('run_ai_probe') else 'false'}",
            f"idempotency_key={dedup.get('idempotency_key', '')}",
            f"marker={dedup.get('marker', '')}",
        ]
        safe = [ln.replace("\r", " ").replace("\n", " ") for ln in lines]
        with open(args.github_output, "a", encoding="utf-8") as fh:
            fh.write("\n".join(safe) + "\n")

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
