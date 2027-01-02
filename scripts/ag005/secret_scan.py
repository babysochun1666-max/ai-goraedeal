#!/usr/bin/env python3
"""Pre-publish secret scanner for public GitHub Issue/PR comments and artifacts."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Optional

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("github_classic_pat", re.compile(r"\bgh[pousr]_[0-9A-Za-z]{36,}\b")),
    ("github_fine_grained_pat", re.compile(r"\bgithub_pat_[0-9A-Za-z_]{22,}\b")),
    ("openai_like_key", re.compile(r"\bsk-[A-Za-z0-9\-_]{20,}\b")),
    ("anthropic_like_key", re.compile(r"\bsk-ant-[A-Za-z0-9\-_]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]{20,}=*")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9\-_]{10,}\.[A-Za-z0-9\-_]{10,}\.[A-Za-z0-9\-_]{10,}\b")),
    (
        "secret_assignment",
        re.compile(
            r"(?i)\b(GEMINI_API_KEY|GH_TOKEN|GITHUB_TOKEN|OPENAI_API_KEY|ANTHROPIC_API_KEY)\s*[:=]\s*['\"]?[A-Za-z0-9\-_]{16,}['\"]?"
        ),
    ),
]


def scan_text(text: str) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for name, pattern in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            line_no = text.count("\n", 0, match.start()) + 1
            findings.append({"rule": name, "line": line_no, "length": len(match.group(0))})
    return findings


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Scan files for secrets before publishing.")
    parser.add_argument("files", nargs="+")
    args = parser.parse_args(argv)

    all_findings: dict[str, list[dict[str, Any]]] = {}
    for file_str in args.files:
        path = Path(file_str)
        if not path.exists():
            print(json.dumps({"ok": False, "error": f"missing_file:{file_str}"}))
            return 2
        text = path.read_text(encoding="utf-8", errors="replace")
        found = scan_text(text)
        if found:
            all_findings[file_str] = found

    ok = len(all_findings) == 0
    print(json.dumps({"ok": ok, "findings": all_findings}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
