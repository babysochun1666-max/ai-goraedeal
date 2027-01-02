#!/usr/bin/env python3
"""Free-tier Gemini API & Antigravity CLI (agy) compatibility probe for AG-005.

Cost-safety guarantees:
- Explicitly allows ONLY models documented as Free Tier eligible (gemini-helium, gemini-4-hydrogen).
- Explicitly blocks paid-only models (gemini-4-carbon, gemini-4-neon) and deprecated models (gemini-4-argon).
- Never enables Google Search / Maps grounding tools (which can incur fees).
- Never prints or logs API keys or credentials.
- Requires explicit --confirm-free-tier flag before making any live API/CLI call.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

# Checked against https://aistudio.google.com/docs/pricing (2027-01-01)
FREE_TIER_API_MODELS = frozenset({"gemini-helium", "gemini-4-hydrogen"})
FREE_TIER_CLI_SLUGS = frozenset(
    {
        "gemini-helium-low",
        "gemini-helium-medium",
        "gemini-helium-high",
        "gemini-4-hydrogen-low",
        "gemini-4-hydrogen-medium",
        "gemini-4-hydrogen-high",
    }
)
PAID_OR_DEPRECATED_PREFIXES = (
    "gemini-4-carbon",
    "gemini-4-neon",
    "gemini-4-argon",
)

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def validate_model_free_tier(model: str, *, surface: str = "api") -> tuple[bool, str]:
    norm = model.strip().lower()
    if any(norm.startswith(prefix) for prefix in PAID_OR_DEPRECATED_PREFIXES):
        return False, f"blocked_paid_or_deprecated_model:{model}"
    if surface == "api":
        if norm in FREE_TIER_API_MODELS:
            return True, "allowed_free_tier_api_model"
        return False, f"unlisted_api_model_blocked:{model}"
    if surface == "cli":
        if norm in FREE_TIER_CLI_SLUGS:
            return True, "allowed_free_tier_cli_slug"
        return False, f"unlisted_cli_slug_blocked:{model}"
    return False, f"unknown_surface:{surface}"


def check_settings_provider(settings_path: Path) -> dict[str, Any]:
    """Verify Antigravity CLI settings.json has modelProvider == 'gemini'."""
    if not settings_path.exists():
        return {"exists": False, "model_provider": None, "ok": False, "reason": "settings_missing"}
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"exists": True, "model_provider": None, "ok": False, "reason": f"invalid_json:{exc}"}
    provider = data.get("modelProvider")
    ok = provider == "gemini"
    return {
        "exists": True,
        "model_provider": provider,
        "ok": ok,
        "reason": "ok" if ok else "modelProvider_must_be_gemini",
    }


def _secret_present(env_var: str = "GEMINI_API_KEY") -> bool:
    return bool(os.environ.get(env_var, "").strip())


def run_dry_run(api_model: str, cli_model: str, settings_path: Path) -> dict[str, Any]:
    api_ok, api_reason = validate_model_free_tier(api_model, surface="api")
    cli_ok, cli_reason = validate_model_free_tier(cli_model, surface="cli")
    agy_path = shutil.which("agy")
    settings = check_settings_provider(settings_path)
    key_set = _secret_present("GEMINI_API_KEY")
    blockers: list[str] = []
    if not api_ok:
        blockers.append(api_reason)
    if not cli_ok:
        blockers.append(cli_reason)
    if not agy_path:
        blockers.append("agy_binary_not_installed")
    if not key_set:
        blockers.append("GEMINI_API_KEY_not_set")
    if not settings["ok"]:
        blockers.append(f"cli_settings:{settings['reason']}")

    return {
        "mode": "dry-run",
        "execution_mode": "SCRIPT_ONLY",
        "live_compatibility_status": "UNVERIFIED",
        "api_model_check": {"model": api_model, "allowed": api_ok, "reason": api_reason},
        "cli_model_check": {"model": cli_model, "allowed": cli_ok, "reason": cli_reason},
        "agy_installed": bool(agy_path),
        "gemini_api_key_present": key_set,
        "cli_settings": settings,
        "ready_for_live_probe": len(blockers) == 0,
        "blockers": blockers,
        "cost_usd": 0,
    }


def run_api_probe(api_model: str, *, confirm_free_tier: bool, timeout_s: int = 15) -> dict[str, Any]:
    allowed, reason = validate_model_free_tier(api_model, surface="api")
    if not allowed:
        return {"ok": False, "execution_mode": "SCRIPT_ONLY", "status": "BLOCKED", "reason": reason}
    if not confirm_free_tier:
        return {
            "ok": False,
            "execution_mode": "SCRIPT_ONLY",
            "status": "BLOCKED",
            "reason": "missing_confirm_free_tier_flag",
        }
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return {
            "ok": False,
            "execution_mode": "SCRIPT_ONLY",
            "status": "UNVERIFIED",
            "reason": "GEMINI_API_KEY_not_set",
        }

    url = f"{GEMINI_API_BASE}/{api_model}:generateContent"
    body = json.dumps(
        {
            "contents": [{"parts": [{"text": "Reply with exactly OK"}]}],
            "generationConfig": {"maxOutputTokens": 16, "temperature": 0},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,  # Header avoids leaking key in URL query logs
        },
        method="POST",
    )
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            status_code = resp.status
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return {
            "ok": False,
            "execution_mode": "AI_LIVE",
            "status": "HTTP_ERROR",
            "http_status": exc.code,
            "model": api_model,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "note": "429=rate_limit, 403/400=key_or_model_tier_error (key omitted)",
        }
    except (urllib.error.URLError, TimeoutError) as exc:
        return {
            "ok": False,
            "execution_mode": "AI_LIVE",
            "status": "NETWORK_ERROR",
            "reason": type(exc).__name__,
            "model": api_model,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
        }

    parsed = json.loads(raw)
    usage = parsed.get("usageMetadata", {})
    text = ""
    candidates = parsed.get("candidates") or []
    if candidates:
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        text = "".join(str(p.get("text", "")) for p in parts).strip()

    return {
        "ok": status_code == 200 and bool(text),
        "execution_mode": "AI_LIVE",
        "status": "PASS" if (status_code == 200 and bool(text)) else "FAIL",
        "http_status": status_code,
        "model": api_model,
        "response_preview": text[:64],
        "usage": {
            "promptTokenCount": usage.get("promptTokenCount"),
            "candidatesTokenCount": usage.get("candidatesTokenCount"),
            "totalTokenCount": usage.get("totalTokenCount"),
        },
        "latency_ms": round((time.monotonic() - t0) * 1000, 1),
    }


def run_cli_probe(cli_model: str, *, confirm_free_tier: bool, timeout_s: int = 60) -> dict[str, Any]:
    allowed, reason = validate_model_free_tier(cli_model, surface="cli")
    if not allowed:
        return {"ok": False, "execution_mode": "SCRIPT_ONLY", "status": "BLOCKED", "reason": reason}
    if not confirm_free_tier:
        return {
            "ok": False,
            "execution_mode": "SCRIPT_ONLY",
            "status": "BLOCKED",
            "reason": "missing_confirm_free_tier_flag",
        }
    agy_path = shutil.which("agy")
    if not agy_path:
        return {
            "ok": False,
            "execution_mode": "SCRIPT_ONLY",
            "status": "UNVERIFIED",
            "reason": "agy_binary_not_installed",
        }
    if not _secret_present("GEMINI_API_KEY"):
        return {
            "ok": False,
            "execution_mode": "SCRIPT_ONLY",
            "status": "UNVERIFIED",
            "reason": "GEMINI_API_KEY_not_set",
        }

    # Isolate HOME so we do not mutate the operator's real ~/.gemini settings
    with tempfile.TemporaryDirectory(prefix="ag005-agy-probe-") as tmp_home:
        cfg_dir = Path(tmp_home) / ".gemini" / "antigravity-cli"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "settings.json").write_text(
            json.dumps({"modelProvider": "gemini"}, indent=2) + "\n",
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["HOME"] = tmp_home
        cmd = [
            agy_path,
            "-p",
            "Reply with exactly: OK",
            "--model",
            cli_model,
            "--output-format",
            "json",
            "--print-timeout",
            f"{timeout_s}s",
        ]
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_s + 15,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "execution_mode": "AI_LIVE",
                "status": "TIMEOUT",
                "model": cli_model,
                "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            }

        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        try:
            envelope = json.loads(proc.stdout)
        except json.JSONDecodeError:
            return {
                "ok": False,
                "execution_mode": "AI_LIVE",
                "status": "INVALID_CLI_JSON",
                "exit_code": proc.returncode,
                "model": cli_model,
                "latency_ms": latency_ms,
                "stderr_len": len(proc.stderr or ""),
            }

        cli_status = str(envelope.get("status", ""))
        response_text = str(envelope.get("response", "")).strip()
        ok = proc.returncode == 0 and cli_status == "SUCCESS" and response_text == "OK"
        return {
            "ok": ok,
            "execution_mode": "AI_LIVE",
            "status": "PASS" if ok else "FAIL",
            "exit_code": proc.returncode,
            "cli_status": cli_status,
            "model": cli_model,
            "response_match_exact_ok": response_text == "OK",
            "usage": envelope.get("usage", {}),
            "latency_ms": latency_ms,
        }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AG-005 free-tier Gemini API / agy CLI compatibility probe.")
    parser.add_argument("--mode", choices=("dry-run", "api-probe", "cli-probe"), default="dry-run")
    parser.add_argument("--api-model", default="gemini-helium")
    parser.add_argument("--cli-model", default="gemini-helium-medium")
    parser.add_argument(
        "--settings-path",
        default=str(Path.home() / ".gemini" / "antigravity-cli" / "settings.json"),
    )
    parser.add_argument("--confirm-free-tier", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)

    if args.mode == "dry-run":
        result = run_dry_run(args.api_model, args.cli_model, Path(args.settings_path))
        code = 0
    elif args.mode == "api-probe":
        result = run_api_probe(args.api_model, confirm_free_tier=args.confirm_free_tier)
        code = 0 if result.get("ok") else 1
    else:
        result = run_cli_probe(args.cli_model, confirm_free_tier=args.confirm_free_tier)
        code = 0 if result.get("ok") else 1

    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return code


if __name__ == "__main__":
    sys.exit(main())
