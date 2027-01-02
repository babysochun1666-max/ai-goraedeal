#!/usr/bin/env python3
"""Render sanitized Markdown report comment for GitHub Issue #1 (AG-005)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ag005.secret_scan import scan_text

KST = timezone(timedelta(hours=9))


def render_report(
    *,
    task_id: str,
    target_commit: str,
    target_branch: str,
    trigger_event: str,
    verdict: dict[str, Any],
    idempotency_marker: str,
    run_url: str = "",
    ai_compat: Optional[dict[str, Any]] = None,
) -> str:
    now_kst = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    status = str(verdict.get("verdict", "ERROR")).upper()
    if status not in {"PASS", "FAIL", "ERROR"}:
        status = "ERROR"
    exec_mode = str(verdict.get("execution_mode", "SCRIPT_ONLY"))
    total = int(verdict.get("total", 0))
    passed = int(verdict.get("passed", 0))
    failed = int(verdict.get("failed", 0))
    errors = int(verdict.get("errors", 0))
    skipped = int(verdict.get("skipped", 0))
    reasons = verdict.get("reasons") or []

    mode_label = (
        "스크립트 자동 검증 (SCRIPT_ONLY · AI API 호출 없음)"
        if exec_mode == "SCRIPT_ONLY"
        else f"AI 연동 실행 ({exec_mode})"
    )
    ai_section = "- AI CLI/Gemini API 실호환 검증: 미실행 (UNVERIFIED)"
    if ai_compat:
        ai_section = (
            f"- AI 호환 검증 상태: `{ai_compat.get('live_compatibility_status', ai_compat.get('status', 'UNVERIFIED'))}`"
            f" (mode: `{ai_compat.get('mode', 'unknown')}`)"
        )

    lines = [
        f"<!-- ag005-bot-report: {task_id} -->",
        idempotency_marker.strip(),
        f"[{task_id} / 기술검증본부장 Antigravity 자동 검증 보고]",
        "",
        f"- 판정: **{status}**",
        f"- 실행 구분: `{exec_mode}` — {mode_label}",
        f"- 트리거: `{trigger_event}`",
        f"- 실행 시각(KST): `{now_kst}`",
        f"- 대상 브랜치/커밋: `{target_branch}` @ `{target_commit}`",
        f"- 테스트 수치: total `{total}` / PASS `{passed}` / FAIL `{failed}` / ERROR `{errors}` / SKIP `{skipped}`",
    ]
    if reasons:
        lines.append(f"- 실패/차단 사유: `{', '.join(str(r) for r in reasons)}`")
    lines.append(ai_section)
    if run_url:
        lines.append(f"- 실행 로그: {run_url}")
    lines.extend(
        [
            "",
            "■ 안전 확인",
            "- 추가 비용: 0원 (유료 API·결제 없음)",
            "- `main` 변경·운영 배포·자동 병합 없음",
            "- 비밀키/토큰 스캔 통과 후 게시",
        ]
    )
    return "\n".join(lines) + "\n"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Render secret-checked Issue #1 report.")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--target-commit", required=True)
    parser.add_argument("--target-branch", required=True)
    parser.add_argument("--trigger-event", required=True)
    parser.add_argument("--verdict-path", required=True)
    parser.add_argument("--marker", required=True)
    parser.add_argument("--run-url", default="")
    parser.add_argument("--ai-compat-path", default="")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    vp = Path(args.verdict_path)
    if vp.exists():
        verdict = json.loads(vp.read_text(encoding="utf-8"))
    else:
        verdict = {
            "verdict": "ERROR",
            "ok": False,
            "execution_mode": "SCRIPT_ONLY",
            "total": 0,
            "passed": 0,
            "failed": 0,
            "errors": 1,
            "skipped": 0,
            "reasons": ["MISSING_RESULT:verdict_file_absent"],
        }

    ai_compat = None
    if args.ai_compat_path and Path(args.ai_compat_path).exists():
        ai_compat = json.loads(Path(args.ai_compat_path).read_text(encoding="utf-8"))

    md = render_report(
        task_id=args.task_id,
        target_commit=args.target_commit,
        target_branch=args.target_branch,
        trigger_event=args.trigger_event,
        verdict=verdict,
        idempotency_marker=args.marker,
        run_url=args.run_url,
        ai_compat=ai_compat,
    )
    findings = scan_text(md)
    if findings:
        print(json.dumps({"ok": False, "error": "secret_detected", "findings": findings}))
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    print(json.dumps({"ok": True, "out": str(out), "bytes": len(md.encode("utf-8"))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
