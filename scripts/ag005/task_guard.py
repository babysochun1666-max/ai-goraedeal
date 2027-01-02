#!/usr/bin/env python3
"""Fail-closed task assignment validator for AG-005.

Only accepts tasks explicitly addressed to Antigravity with a valid sender,
recipient, task ID (AG-XXX), target branch (never mutating main/master), and
target commit SHA (7-40 hex chars, optionally verified against local git).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

DEFAULT_ALLOWED_LOGINS = frozenset({"babysochun1666-max"})
DEFAULT_ALLOWED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
DEFAULT_ALLOWED_SENDERS = frozenset(
    {
        "GPT",
        "AI고래딜 부사장 GPT",
        "CEO",
        "대표이사",
    }
)
DEFAULT_ALLOWED_ISSUES = frozenset({1})
FORBIDDEN_TARGET_BRANCHES = frozenset({"main", "master"})
ACCEPTED_RECIPIENT_TOKENS = frozenset(
    {
        "antigravity",
        "기술검증본부장 antigravity",
        "기술검증본부 antigravity",
    }
)
BOT_REPORT_MARKERS = (
    "<!-- ag005-bot-report:",
    "<!-- ag005-idempotency:",
    "자동 실행 보고",
    "결과 보고",
    "기술검증본부장 Antigravity 보고",
    "플랫폼개발팀장 보고",
)

TASK_ID_RE = re.compile(r"^AG-\d{3,5}$")
SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,127}$")
DIRECTIVE_JSON_RE = re.compile(r"<!--\s*ag-task:\s*(\{.*?\})\s*-->", re.DOTALL)
HEADER_BRACKET_RE = re.compile(r"^\s*\[([^\]]+)\]", re.MULTILINE)
KV_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(sender|발신자|to|recipient|수신자|task_id|업무\s*ID|commit|target_commit|대상\s*커밋|branch|target_branch|대상\s*브랜치|mode|모드|hop_count|force_rerun|dry_run|run_ai_probe)\s*[:：]\s*(.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)

KV_ALIASES = {
    "branch": "target_branch",
    "commit": "target_commit",
    "sender": "sender",
    "발신자": "sender",
    "to": "recipient",
    "recipient": "recipient",
    "수신자": "recipient",
    "task_id": "task_id",
    "업무 id": "task_id",
    "업무id": "task_id",
    "target_commit": "target_commit",
    "대상 커밋": "target_commit",
    "대상커밋": "target_commit",
    "target_branch": "target_branch",
    "대상 브랜치": "target_branch",
    "대상브랜치": "target_branch",
    "mode": "mode",
    "모드": "mode",
    "hop_count": "hop_count",
    "force_rerun": "force_rerun",
    "dry_run": "dry_run",
    "run_ai_probe": "run_ai_probe",
}


@dataclass
class GuardResult:
    accepted: bool
    reason: str
    event_name: str
    task_id: str = ""
    sender: str = ""
    recipient: str = ""
    target_commit: str = ""
    target_branch: str = ""
    issue_number: int = 0
    comment_id: int = 0
    author_login: str = ""
    mode: str = "verify"
    hop_count: int = 0
    force_rerun: bool = False
    dry_run: bool = True
    run_ai_probe: bool = False
    checks: dict[str, bool] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "y"}:
            return True
        if lowered in {"false", "0", "no", "n"}:
            return False
    return default


def _normalize_recipient(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip().lstrip("@")).lower()


def _normalize_sender(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip())


def _is_direct_antigravity_recipient(raw: str) -> bool:
    if not raw or "→" in raw or "->" in raw:
        return False
    # Reject multi-recipient broadcast syntax like "Claude, Antigravity" or "Pickle/Antigravity"
    if any(sep in raw for sep in (",", "/", "|", "·", ";", "&")):
        return False
    return _normalize_recipient(raw) in ACCEPTED_RECIPIENT_TOKENS


def _is_allowed_sender(raw: str, allowed_senders: frozenset[str]) -> bool:
    norm = _normalize_sender(raw)
    if norm in allowed_senders:
        return True
    lowered = norm.lower()
    return any(lowered == s.lower() for s in allowed_senders)


def _is_bot_or_report_comment(body: str, author_login: str, author_type: str) -> Optional[str]:
    if author_type.lower() == "bot" or author_login.lower().endswith("[bot]"):
        return "bot_actor_blocked"
    if any(marker in body for marker in BOT_REPORT_MARKERS):
        return "self_or_agent_report_blocked"
    return None


def _parse_task_fields_from_body(body: str) -> tuple[dict[str, Any], Optional[str]]:
    """Parse either <!-- ag-task: {...} --> JSON or strict bracket header + key:value lines."""
    match = DIRECTIVE_JSON_RE.search(body)
    if match:
        try:
            parsed = json.loads(match.group(1))
        except json.JSONDecodeError as exc:
            return {}, f"invalid_directive_json:{exc.msg}"
        if not isinstance(parsed, dict):
            return {}, "directive_json_not_object"
        return parsed, None

    fields: dict[str, Any] = {}
    bracket = HEADER_BRACKET_RE.search(body)
    if bracket:
        header = bracket.group(1).strip()
        # Pattern: [AG-005 / AI고래딜 부사장 GPT → 기술검증본부장 Antigravity]
        parts = [p.strip() for p in header.split("/", 1)]
        if len(parts) == 2:
            if TASK_ID_RE.match(parts[0]):
                fields["task_id"] = parts[0]
            route = parts[1]
            if "→" in route or "->" in route:
                arrow = "→" if "→" in route else "->"
                chain = [c.strip() for c in route.split(arrow)]
                if len(chain) == 2:
                    fields["sender"] = chain[0]
                    fields["recipient"] = chain[1]
                elif len(chain) > 2:
                    return fields, "multi_hop_recipient_rejected"
        elif TASK_ID_RE.match(parts[0]):
            fields["task_id"] = parts[0]

    for m in KV_LINE_RE.finditer(body):
        raw_key = re.sub(r"\s+", " ", m.group(1).strip().lower())
        key = KV_ALIASES.get(raw_key)
        if key:
            value = m.group(2).strip().strip("`")
            if key in fields and fields[key] != value:
                return {}, "conflicting_task_fields"
            fields[key] = value

    return fields, None


def verify_commit_in_git(repo_dir: str, commit_sha: str) -> tuple[bool, str]:
    """Verify commit exists locally in git and return full 40-char SHA."""
    if not SHA_RE.match(commit_sha):
        return False, ""
    try:
        proc = subprocess.run(
            ["git", "-C", repo_dir, "rev-parse", "--verify", f"{commit_sha}^{{commit}}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, ""
    if proc.returncode != 0:
        return False, ""
    full_sha = proc.stdout.strip().lower()
    if not re.match(r"^[0-9a-f]{40}$", full_sha):
        return False, ""
    return True, full_sha


def _validate_core(
    *,
    event_name: str,
    fields: dict[str, Any],
    issue_number: int,
    comment_id: int,
    author_login: str,
    author_type: str,
    author_association: str,
    allowed_logins: frozenset[str],
    allowed_associations: frozenset[str],
    allowed_senders: frozenset[str],
    allowed_issues: frozenset[int],
    max_hop_count: int,
    repo_dir: Optional[str],
    default_dry_run: bool,
) -> GuardResult:
    checks: dict[str, bool] = {}

    task_id = str(fields.get("task_id", "")).strip().upper()
    sender = str(fields.get("sender", "")).strip()
    recipient = str(fields.get("recipient", "")).strip()
    target_commit = str(fields.get("target_commit", "")).strip().lower()
    target_branch = str(fields.get("target_branch", "")).strip()
    mode = str(fields.get("mode", "verify")).strip().lower() or "verify"
    force_rerun = _parse_bool(fields.get("force_rerun", False), default=False)
    dry_run = _parse_bool(fields.get("dry_run", default_dry_run), default=default_dry_run)
    run_ai_probe = _parse_bool(fields.get("run_ai_probe", False), default=False)

    raw_hop = fields.get("hop_count", 0)
    try:
        hop_count = int(raw_hop)
        hop_valid = 0 <= hop_count <= max_hop_count
    except (TypeError, ValueError):
        hop_count = -1
        hop_valid = False

    def fail(reason: str) -> GuardResult:
        return GuardResult(
            accepted=False,
            reason=reason,
            event_name=event_name,
            task_id=task_id,
            sender=sender,
            recipient=recipient,
            target_commit=target_commit,
            target_branch=target_branch,
            issue_number=issue_number,
            comment_id=comment_id,
            author_login=author_login,
            mode=mode,
            hop_count=hop_count,
            force_rerun=force_rerun,
            dry_run=dry_run,
            run_ai_probe=run_ai_probe,
            checks=checks,
        )

    # Actor authorization
    if event_name == "issue_comment":
        checks["issue_allowed"] = issue_number in allowed_issues
        if not checks["issue_allowed"]:
            return fail("issue_not_allowlisted")

        checks["author_not_bot"] = (
            author_type.lower() != "bot" and not author_login.lower().endswith("[bot]")
        )
        if not checks["author_not_bot"]:
            return fail("bot_actor_blocked")

        checks["author_login_allowed"] = author_login in allowed_logins
        if not checks["author_login_allowed"]:
            return fail("author_login_not_allowed")

        checks["author_association_allowed"] = author_association in allowed_associations
        if not checks["author_association_allowed"]:
            return fail("author_association_not_allowed")
    elif event_name == "workflow_dispatch":
        checks["author_not_bot"] = (
            author_type.lower() != "bot" and not author_login.lower().endswith("[bot]")
        )
        checks["author_login_allowed"] = author_login in allowed_logins
        if not checks["author_not_bot"]:
            return fail("bot_actor_blocked")
        if not checks["author_login_allowed"]:
            return fail("author_login_not_allowed")
        checks["issue_allowed"] = issue_number in allowed_issues
        if not checks["issue_allowed"]:
            return fail("issue_not_allowlisted")

    # Sender & direct recipient verification
    checks["task_id_valid"] = bool(TASK_ID_RE.match(task_id))
    if not checks["task_id_valid"]:
        return fail("invalid_or_missing_task_id")

    checks["sender_allowed"] = _is_allowed_sender(sender, allowed_senders)
    if not checks["sender_allowed"]:
        return fail("sender_not_allowed")

    checks["recipient_direct_antigravity"] = _is_direct_antigravity_recipient(recipient)
    if not checks["recipient_direct_antigravity"]:
        return fail("recipient_mismatch")

    # Hop count bound (anti-loop)
    checks["hop_within_limit"] = hop_valid
    if not checks["hop_within_limit"]:
        return fail("hop_count_exceeded")

    # Mode allowlist (no merge/deploy/paid operations)
    checks["mode_allowed"] = mode in {"verify", "qa-smoke", "ai-compat-dry-run"}
    if not checks["mode_allowed"]:
        return fail("mode_not_allowed")

    # Target branch policy: never mutate main/master; read-only verification only on explicit non-main ref or dev/feat
    checks["target_branch_safe"] = bool(
        target_branch
        and BRANCH_RE.match(target_branch)
        and ".." not in target_branch
        and target_branch.lower() not in FORBIDDEN_TARGET_BRANCHES
        and (target_branch == "dev" or target_branch.startswith("feat/"))
    )
    if not checks["target_branch_safe"]:
        return fail("target_branch_missing_or_forbidden")

    # Target commit validation
    checks["target_commit_format"] = bool(SHA_RE.match(target_commit))
    if not checks["target_commit_format"]:
        return fail("invalid_or_missing_target_commit")

    if repo_dir:
        ok, full_sha = verify_commit_in_git(repo_dir, target_commit)
        checks["target_commit_exists_in_git"] = ok
        if not ok:
            return fail("target_commit_not_found")
        target_commit = full_sha
        # A local object alone is insufficient. Verify reachability on the named branch.
        for ref in (f"refs/remotes/origin/{target_branch}", f"refs/heads/{target_branch}"):
            if subprocess.run(["git", "-C", repo_dir, "show-ref", "--verify", "--quiet", ref],
                              timeout=10).returncode == 0:
                checks["on_target_branch"] = subprocess.run(
                    ["git", "-C", repo_dir, "merge-base", "--is-ancestor", full_sha, ref],
                    timeout=10,
                ).returncode == 0
                break
        if not checks.get("on_target_branch"):
            return fail("commit_not_on_target_branch")

    return GuardResult(
        accepted=True,
        reason="accepted",
        event_name=event_name,
        task_id=task_id,
        sender=sender,
        recipient=recipient,
        target_commit=target_commit,
        target_branch=target_branch,
        issue_number=issue_number,
        comment_id=comment_id,
        author_login=author_login,
        mode=mode,
        hop_count=hop_count,
        force_rerun=force_rerun,
        dry_run=dry_run,
        run_ai_probe=run_ai_probe,
        checks=checks,
    )


def evaluate_event(
    event_name: str,
    payload: dict[str, Any],
    *,
    allowed_logins: frozenset[str] = DEFAULT_ALLOWED_LOGINS,
    allowed_associations: frozenset[str] = DEFAULT_ALLOWED_ASSOCIATIONS,
    allowed_senders: frozenset[str] = DEFAULT_ALLOWED_SENDERS,
    allowed_issues: frozenset[int] = DEFAULT_ALLOWED_ISSUES,
    max_hop_count: int = 2,
    repo_dir: Optional[str] = None,
    default_dry_run: bool = True,
) -> GuardResult:
    if event_name == "issue_comment":
        action = str(payload.get("action", "")).strip()
        if action != "created":
            return GuardResult(
                accepted=False,
                reason=f"unsupported_action:{action}",
                event_name=event_name,
                checks={"action_created": False},
            )
        issue = payload.get("issue") or {}
        if issue.get("pull_request") is not None:
            return GuardResult(
                accepted=False,
                reason="pr_comment_ignored_for_issue_queue",
                event_name=event_name,
                issue_number=int(issue.get("number") or 0),
                checks={"is_issue_not_pr": False},
            )
        comment = payload.get("comment") or {}
        user = comment.get("user") or {}
        body = str(comment.get("body") or "")
        author_login = str(user.get("login") or "")
        author_type = str(user.get("type") or "")
        author_association = str(comment.get("author_association") or "")
        issue_number = int(issue.get("number") or 0)
        comment_id = int(comment.get("id") or 0)

        bot_reason = _is_bot_or_report_comment(body, author_login, author_type)
        if bot_reason:
            return GuardResult(
                accepted=False,
                reason=bot_reason,
                event_name=event_name,
                issue_number=issue_number,
                comment_id=comment_id,
                author_login=author_login,
                checks={"not_bot_or_report": False},
            )

        fields, parse_err = _parse_task_fields_from_body(body)
        if parse_err:
            return GuardResult(
                accepted=False,
                reason=parse_err,
                event_name=event_name,
                issue_number=issue_number,
                comment_id=comment_id,
                author_login=author_login,
                checks={"payload_parsed": False},
            )

        return _validate_core(
            event_name=event_name,
            fields=fields,
            issue_number=issue_number,
            comment_id=comment_id,
            author_login=author_login,
            author_type=author_type,
            author_association=author_association,
            allowed_logins=allowed_logins,
            allowed_associations=allowed_associations,
            allowed_senders=allowed_senders,
            allowed_issues=allowed_issues,
            max_hop_count=max_hop_count,
            repo_dir=repo_dir,
            default_dry_run=default_dry_run,
        )

    if event_name == "workflow_dispatch":
        inputs = payload.get("inputs") or {}
        sender_obj = payload.get("sender") or {}
        author_login = str(sender_obj.get("login") or os.environ.get("GITHUB_ACTOR") or "")
        author_type = str(sender_obj.get("type") or "User")
        issue_number = 0
        try:
            issue_number = int(inputs.get("issue_number", 1))
        except (TypeError, ValueError):
            issue_number = 0
        fields = {
            "task_id": inputs.get("task_id", ""),
            "sender": inputs.get("sender", "GPT"),
            "recipient": inputs.get("recipient", ""),
            "target_commit": inputs.get("target_commit", ""),
            "target_branch": inputs.get("target_branch", ""),
            "mode": inputs.get("mode", "verify"),
            "hop_count": inputs.get("hop_count", 0),
            "force_rerun": inputs.get("force_rerun", False),
            "dry_run": inputs.get("dry_run", default_dry_run),
            "run_ai_probe": inputs.get("run_ai_probe", False),
        }
        return _validate_core(
            event_name=event_name,
            fields=fields,
            issue_number=issue_number,
            comment_id=0,
            author_login=author_login,
            author_type=author_type,
            author_association="OWNER",
            allowed_logins=allowed_logins,
            allowed_associations=allowed_associations,
            allowed_senders=allowed_senders,
            allowed_issues=allowed_issues,
            max_hop_count=max_hop_count,
            repo_dir=repo_dir,
            default_dry_run=default_dry_run,
        )

    if event_name == "schedule":
        # Schedule itself does not execute arbitrary work; it requires explicit task discovery via caller.
        return GuardResult(
            accepted=False,
            reason="schedule_requires_polled_comment_evaluation",
            event_name=event_name,
            checks={"schedule_poll_only": True},
        )

    return GuardResult(
        accepted=False,
        reason=f"unsupported_event:{event_name}",
        event_name=event_name,
        checks={"event_supported": False},
    )


def _write_github_output(result: GuardResult, output_path: str) -> None:
    lines = [
        f"accepted={'true' if result.accepted else 'false'}",
        f"reason={result.reason}",
        f"task_id={result.task_id}",
        f"sender={result.sender}",
        f"recipient={result.recipient}",
        f"target_commit={result.target_commit}",
        f"target_branch={result.target_branch}",
        f"issue_number={result.issue_number}",
        f"comment_id={result.comment_id}",
        f"mode={result.mode}",
        f"hop_count={result.hop_count}",
        f"force_rerun={'true' if result.force_rerun else 'false'}",
        f"dry_run={'true' if result.dry_run else 'false'}",
        f"run_ai_probe={'true' if result.run_ai_probe else 'false'}",
    ]
    # Guard against newline injection into GITHUB_OUTPUT
    safe_lines = [line.replace("\r", " ").replace("\n", " ") for line in lines]
    with open(output_path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(safe_lines) + "\n")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Validate AG-005 incoming task event.")
    parser.add_argument("--event-name", required=True)
    parser.add_argument("--event-path", required=True)
    parser.add_argument("--repo-dir", default=None)
    parser.add_argument("--github-output", default=None)
    parser.add_argument("--allowed-logins", default=",".join(sorted(DEFAULT_ALLOWED_LOGINS)))
    parser.add_argument("--allowed-issues", default="1")
    parser.add_argument("--default-dry-run", action="store_true", default=True)
    args = parser.parse_args(argv)

    with open(args.event_path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)

    allowed_logins = frozenset(x.strip() for x in args.allowed_logins.split(",") if x.strip())
    allowed_issues = frozenset(int(x.strip()) for x in args.allowed_issues.split(",") if x.strip())

    result = evaluate_event(
        args.event_name,
        payload,
        allowed_logins=allowed_logins,
        allowed_issues=allowed_issues,
        repo_dir=args.repo_dir,
        default_dry_run=args.default_dry_run,
    )
    if args.github_output:
        _write_github_output(result, args.github_output)
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
