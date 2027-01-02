#!/usr/bin/env python3
"""Parse and security-lint GitHub Actions workflow YAML files (uses PyYAML or Ruby YAML)."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

SHA_PIN_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*@[0-9a-f]{40}$")
UNTRUSTED_EXPR_RE = re.compile(
    r"\$\{\{\s*github\.event\.(?:comment\.body|issue\.title|issue\.body|pull_request\.title|pull_request\.body|head_commit\.message)"
)


def parse_yaml_file(path: Path) -> Any:
    try:
        import yaml  # type: ignore

        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except ModuleNotFoundError:
        proc = subprocess.run(
            [
                "ruby",
                "-ryaml",
                "-rjson",
                "-e",
                "puts JSON.generate(YAML.load_file(ARGV[0]))",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise ValueError(f"yaml_parse_error:{proc.stderr.strip()}")
        return json.loads(proc.stdout)


def lint_workflow(path: Path) -> list[str]:
    issues: list[str] = []
    try:
        doc = parse_yaml_file(path)
    except Exception as exc:
        return [f"{path.name}: {exc}"]
    if not isinstance(doc, dict):
        return [f"{path.name}: root is not a mapping"]

    # Note: YAML 1.1 parsers (Ruby Psych / PyYAML) parse bare `on:` as boolean True (or "true" via JSON)
    triggers = doc.get("on")
    if triggers is None:
        triggers = doc.get(True)
    if triggers is None:
        triggers = doc.get("true")
    if not triggers:
        issues.append(f"{path.name}: missing 'on' triggers")

    # Enforce empty workflow-level permissions (least privilege)
    if "permissions" not in doc or doc["permissions"] != {}:
        issues.append(f"{path.name}: top-level permissions must be explicitly empty {{}}")

    jobs = doc.get("jobs") or {}
    if not isinstance(jobs, dict) or not jobs:
        issues.append(f"{path.name}: missing jobs")
        return issues

    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        if "permissions" not in job:
            issues.append(f"{path.name}:{job_name}: missing explicit job-level permissions")
        if "timeout-minutes" not in job:
            issues.append(f"{path.name}:{job_name}: missing timeout-minutes")

        perms = job.get("permissions") or {}
        if isinstance(perms, dict):
            has_write_issue = perms.get("issues") == "write" or perms.get("pull-requests") == "write"
            has_contents_write = perms.get("contents") == "write"
            if has_contents_write:
                issues.append(f"{path.name}:{job_name}: contents:write is forbidden in AG-005 workflows")
            if job_name in {"guard", "verify", "test", "ai_compat_probe"} and has_write_issue:
                issues.append(
                    f"{path.name}:{job_name}: verification/guard job must NOT hold issues/pull-requests write permission"
                )
            if job_name == "publish_report":
                for step in job.get("steps") or []:
                    uses = str((step or {}).get("uses") or "")
                    if uses.startswith("actions/checkout"):
                        issues.append(
                            f"{path.name}:{job_name}: publish_report job must NOT checkout code"
                        )

        for idx, step in enumerate(job.get("steps") or []):
            if not isinstance(step, dict):
                continue
            uses = str(step.get("uses") or "")
            if uses and not SHA_PIN_RE.match(uses):
                issues.append(f"{path.name}:{job_name}:step[{idx}]: action not pinned to 40-char SHA: {uses}")
            run_cmd = str(step.get("run") or "")
            if UNTRUSTED_EXPR_RE.search(run_cmd):
                issues.append(
                    f"{path.name}:{job_name}:step[{idx}]: direct untrusted GitHub expression in shell run"
                )

    return issues


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Validate and security-lint AG-005 GitHub Actions workflows.")
    parser.add_argument("files", nargs="+")
    args = parser.parse_args(argv)

    all_issues: list[str] = []
    for f in args.files:
        all_issues.extend(lint_workflow(Path(f)))

    ok = len(all_issues) == 0
    print(json.dumps({"ok": ok, "files": args.files, "issues": all_issues}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
