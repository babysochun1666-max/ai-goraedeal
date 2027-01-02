#!/usr/bin/env python3
"""Local headless Playwright smoke QA emitting strict AG-005 result_gate JSON.

Uses local static HTTP server (127.0.0.1 ephemeral port) and zero paid APIs.
Auto-uses system Chrome (/usr/bin/google-chrome) if Playwright Chromium is absent.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from playwright.sync_api import sync_playwright


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _start_server(site_dir: Path) -> tuple[socketserver.TCPServer, int]:
    handler = functools.partial(_QuietHandler, directory=str(site_dir))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def _resolve_browser_executable() -> Optional[str]:
    env_bin = os.environ.get("CHROME_BIN")
    if env_bin and Path(env_bin).exists():
        return env_bin
    for candidate in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"):
        if Path(candidate).exists():
            return candidate
    for name in ("google-chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _git_head_sha(repo_dir: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.stdout.strip().lower() if proc.returncode == 0 else "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def _run_viewport(browser: Any, url: str, width: int, height: int, mobile: bool) -> list[dict[str, Any]]:
    tag = "mobile" if mobile else "pc"
    items: list[dict[str, Any]] = []

    def record(name: str, passed: bool, detail: Any = "") -> None:
        items.append(
            {
                "name": f"[{tag}] {name}",
                "outcome": "PASS" if passed else "FAIL",
                "detail": str(detail)[:240],
            }
        )

    ctx_kwargs: dict[str, Any] = {"viewport": {"width": width, "height": height}}
    if mobile:
        ctx_kwargs.update({"is_mobile": True, "has_touch": True})
    ctx = browser.new_context(**ctx_kwargs)
    page = ctx.new_page()

    console_errors: list[str] = []
    page_errors: list[str] = []
    failed_reqs: list[str] = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: page_errors.append(str(e)))
    page.on("requestfailed", lambda r: failed_reqs.append(f"{r.url}: {r.failure}"))

    try:
        page.goto(url, wait_until="load", timeout=45000)
        page.wait_for_timeout(800)

        # 1. Open all-category sheet and verify 13 groups / 96 items
        page.evaluate(
            """() => {
                const btn = document.querySelector('#cats6 .cat-all') || document.querySelector('[data-open-cats]');
                if (btn) btn.click();
            }"""
        )
        page.wait_for_timeout(400)
        cat_info = page.evaluate(
            """() => {
                const sheet = document.getElementById('catSheet');
                const cards = document.querySelectorAll('#catBody .mc-card, #catBody [data-cat-item], .mg-grid button, .mg-grid a');
                const groups = document.querySelectorAll('#catBody .mg-h, section.mg');
                const tabs = document.querySelectorAll('#moreTabs button, #moreTabs [role="tab"]');
                return {
                    open: !!(sheet && !sheet.hidden),
                    cardCount: cards.length,
                    groupCount: groups.length,
                    tabCount: tabs.length,
                };
            }"""
        )
        record(
            "category_sheet_initial_13_groups_96_items",
            cat_info["open"] and cat_info["cardCount"] == 96 and cat_info["groupCount"] == 13 and cat_info["tabCount"] == 14,
            cat_info,
        )

        # 2. Search with leading/trailing spaces: "  간판  "
        page.click("#moreSearch")
        page.fill("#moreSearch", "")
        page.keyboard.type("  간판  ")
        page.wait_for_timeout(300)
        search_info = page.evaluate(
            """() => {
                const cards = document.querySelectorAll('#catBody .mc-card, #catBody [data-cat-item], .mg-grid button, .mg-grid a');
                const hit = document.getElementById('moreHit') || document.querySelector('.cs-hit');
                return {
                    inputVal: document.getElementById('moreSearch').value,
                    cardCount: cards.length,
                    hitText: hit ? hit.textContent.trim() : '',
                };
            }"""
        )
        record(
            "trim_search_ganpan_3_results",
            search_info["cardCount"] == 3 and '검색 결과 3개 · "간판"' in search_info["hitText"],
            search_info,
        )

        # 3. Clear search and verify full 96 restore
        page.click("#moreSearchClear")
        page.wait_for_timeout(300)
        restored = page.evaluate(
            """() => {
                const cards = document.querySelectorAll('#catBody .mc-card, #catBody [data-cat-item], .mg-grid button, .mg-grid a');
                return {
                    inputVal: document.getElementById('moreSearch').value,
                    cardCount: cards.length,
                };
            }"""
        )
        record(
            "clear_restores_96_items",
            restored["inputVal"] == "" and restored["cardCount"] == 96,
            restored,
        )

        # 4. Horizontal overflow check
        overflow = page.evaluate(
            """() => document.documentElement.scrollWidth <= window.innerWidth"""
        )
        record("no_horizontal_overflow", bool(overflow), {"width": width})

        # 5. Close sheet and verify console/JS/network error count == 0
        if page.evaluate("() => !document.getElementById('catSheet').hidden"):
            page.click("#catClose")
            page.wait_for_timeout(200)
        record(
            "zero_console_js_network_errors",
            len(console_errors) == 0 and len(page_errors) == 0 and len(failed_reqs) == 0,
            {"console": console_errors[:3], "page": page_errors[:3], "req": failed_reqs[:3]},
        )
    except Exception as exc:
        items.append({"name": f"[{tag}] runtime_exception", "outcome": "ERROR", "detail": str(exc)[:240]})
    finally:
        ctx.close()
    return items


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run AG-005 local Playwright smoke QA.")
    parser.add_argument("--site-dir", default=".")
    parser.add_argument("--task-id", default="AG-005")
    parser.add_argument("--target-commit", default=None)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    site_dir = Path(args.site_dir).resolve()
    commit = _git_head_sha(site_dir).strip().lower()
    out_path = Path(args.out)

    results: list[dict[str, Any]] = []
    exit_code = 0
    if commit == "unknown" or (args.target_commit and args.target_commit.lower() != commit):
        results.append({"name": "git_head_matches_target", "outcome": "ERROR", "detail": "checkout mismatch"})
        exit_code = 2
    elif not (site_dir / "index.html").exists():
        results.append({"name": "index_html_exists", "outcome": "ERROR", "detail": f"missing {site_dir / 'index.html'}"})
        exit_code = 2
    else:
        httpd, port = _start_server(site_dir)
        url = f"http://127.0.0.1:{port}/index.html"
        exe = _resolve_browser_executable()
        try:
            with sync_playwright() as pw:
                launch_kwargs: dict[str, Any] = {"headless": True}
                if exe:
                    launch_kwargs["executable_path"] = exe
                browser = pw.chromium.launch(**launch_kwargs)
                try:
                    results.extend(_run_viewport(browser, url, 1280, 800, False))
                    results.extend(_run_viewport(browser, url, 390, 844, True))
                finally:
                    browser.close()
        except Exception as exc:
            results.append({"name": "playwright_launch", "outcome": "ERROR", "detail": str(exc)[:240]})
            exit_code = 2
        finally:
            httpd.shutdown()
            httpd.server_close()

    passed = sum(1 for r in results if r["outcome"] == "PASS")
    failed = sum(1 for r in results if r["outcome"] == "FAIL")
    errors = sum(1 for r in results if r["outcome"] == "ERROR")
    skipped = sum(1 for r in results if r["outcome"] == "SKIP")
    total = len(results)

    if errors > 0:
        exit_code = max(exit_code, 2)
    elif failed > 0 or total == 0:
        exit_code = 1

    status = "PASS" if (exit_code == 0 and total > 0 and failed == 0 and errors == 0) else "FAIL"
    payload = {
        "task_id": args.task_id,
        "execution_mode": "SCRIPT_ONLY",
        "target_commit": commit,
        "exit_code": exit_code,
        "total": total,
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "skipped": skipped,
        "status": status,
        "results": results,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"AG-005 smoke QA: {status} ({passed} PASS / {failed} FAIL / {errors} ERROR / total {total})")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
