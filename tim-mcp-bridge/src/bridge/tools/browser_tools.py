"""Headless browser and visual UI verification tools for the Tim MCP bridge.

Playwright is an optional dependency: every tool loads it lazily and returns a
structured ``available: false`` result when it is not installed. Target URLs are
validated against the local/mesh SSRF policy (loopback, RFC1918 private ranges
and Tailscale CGNAT, plus explicitly allowlisted hosts).
"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ._common import (
    ToolError,
    clamp_timeout,
    ok,
    relative_to_workspace,
    require_write_scope,
    resolve_workspace_path,
    tool,
    validate_local_mesh_url,
)

_VIEWPORT_RE = re.compile(r"^\s*(\d{2,4})\s*[xX×]\s*(\d{2,4})\s*$")
_SAFE_SELECTOR_MAX = 500
_MAX_ACTIONS = 50
_MAX_SNAPSHOT_CHARS = 200_000
_MAX_AUDIT_EVENTS = 100
_MAX_AUDIT_TEXT = 1000
_SAFE_NON_NETWORK_SCHEMES = {"about", "blob", "data"}


def _load_playwright() -> Any | None:
    """Return ``sync_playwright`` when Playwright is installed, else ``None``."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - optional dependency, degrade cleanly
        return None
    return sync_playwright


def _parse_viewport(viewport: str) -> tuple[int, int]:
    if not isinstance(viewport, str):
        raise ToolError("viewport must be a string like '1280x800'", "INVALID_VIEWPORT")
    match = _VIEWPORT_RE.match(viewport)
    if match is None:
        raise ToolError("viewport must be a string like '1280x800'", "INVALID_VIEWPORT")
    width, height = int(match.group(1)), int(match.group(2))
    if not (100 <= width <= 4096 and 100 <= height <= 4096):
        raise ToolError(
            "viewport width and height must be between 100 and 4096",
            "INVALID_VIEWPORT",
        )
    return width, height


def _validate_selector(selector: Any, *, label: str = "selector") -> str:
    if not isinstance(selector, str) or not selector.strip():
        raise ToolError(f"{label} must be a non-empty string", "INVALID_SELECTOR")
    if "\x00" in selector or len(selector) > _SAFE_SELECTOR_MAX:
        raise ToolError(f"{label} is invalid or too long", "INVALID_SELECTOR")
    return selector.strip()


def _timeout_ms(timeout_sec: int | float, *, default: int = 30, maximum: int = 120) -> int:
    return int(clamp_timeout(timeout_sec, default=default, maximum=maximum) * 1000)


def _is_allowed_browser_request(url: Any) -> bool:
    """Allow only local/mesh HTTP(S) requests and safe in-browser schemes."""
    if not isinstance(url, str) or not url.strip():
        return False
    candidate = url.strip()
    scheme = urlparse(candidate).scheme.lower()
    if scheme in _SAFE_NON_NETWORK_SCHEMES:
        return True
    if scheme not in {"http", "https"}:
        return False
    try:
        validate_local_mesh_url(candidate)
    except ToolError:
        return False
    return True


def _install_local_request_guard(page: Any) -> None:
    """Block page requests and redirects that resolve to non-local origins."""
    def handle_route(route: Any) -> None:
        request = getattr(route, "request", None)
        url = getattr(request, "url", "") or ""
        if _is_allowed_browser_request(url):
            route.continue_()
        else:
            route.abort()

    page.route("**/*", handle_route)


def _assert_page_origin_allowed(page: Any) -> None:
    current = getattr(page, "url", None)
    if isinstance(current, str) and current and not _is_allowed_browser_request(current):
        raise ToolError(
            f"SSRF refusal: browser navigated to a non-local origin {current!r}",
            "SSRF_REFUSED",
        )


def _slug_for_url(url: str) -> str:
    parsed = urlparse(url)
    raw = f"{parsed.netloc}{parsed.path}"
    slug = re.sub(r"[^A-Za-z0-9]+", "-", raw).strip("-").lower()[:60] or "page"
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
    return f"{slug}-{digest}.png"


def _resolve_screenshot_target(url: str, out_path: str | None) -> Path:
    if out_path is None or not str(out_path).strip():
        target = resolve_workspace_path(
            f".mcp_artifacts/screenshots/{_slug_for_url(url)}",
            must_exist=False,
            allow_root=False,
        )
    else:
        if "\x00" in str(out_path):
            raise ToolError("out_path contains a NUL byte", "INVALID_PATH")
        target = resolve_workspace_path(str(out_path), must_exist=False, allow_root=False)
        if target.suffix.lower() != ".png":
            raise ToolError("out_path must end with .png", "INVALID_PATH")
    require_write_scope(target, allow_artifacts=True)
    if target.exists() and target.is_dir():
        raise ToolError("out_path is a directory", "NOT_A_FILE")
    return target


@tool("write")
def browser_screenshot(
    url: str,
    viewport: str = "1280x800",
    wait_for_selector: str | None = None,
    out_path: str | None = None,
    timeout_sec: int = 30,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Render a URL in headless Chromium and save a workspace-contained PNG screenshot."""
    clean_url = validate_local_mesh_url(url)
    width, height = _parse_viewport(viewport)
    selector = (
        _validate_selector(wait_for_selector, label="wait_for_selector")
        if wait_for_selector is not None
        else None
    )
    target = _resolve_screenshot_target(clean_url, out_path)
    timeout = _timeout_ms(timeout_sec)
    sync_playwright = _load_playwright()
    if sync_playwright is None:
        return ok(
            {
                "available": False,
                "url": clean_url,
                "reason": "playwright is not installed",
                "path": relative_to_workspace(target),
            }
        )

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ToolError(f"cannot create screenshot directory: {exc}", "WRITE_FAILED") from exc

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            _install_local_request_guard(page)
            page.goto(clean_url, wait_until="load", timeout=timeout)
            _assert_page_origin_allowed(page)
            if selector is not None:
                page.wait_for_selector(selector, timeout=timeout)
            title = page.title()
            page.screenshot(path=str(target), type="png")
        finally:
            browser.close()

    if not target.is_file():
        raise ToolError("browser did not produce a screenshot file", "SCREENSHOT_FAILED")
    return ok(
        {
            "available": True,
            "url": clean_url,
            "title": title,
            "path": relative_to_workspace(target),
            "absolute_path": str(target),
            "width": width,
            "height": height,
            "bytes": target.stat().st_size,
            "format": "png",
        }
    )


@tool("read")
def browser_dom_snapshot(
    url: str,
    selector: str = "body",
    max_chars: int = 20000,
    timeout_sec: int = 30,
) -> dict[str, Any]:
    """Render a URL and return a truncated visible-text DOM snapshot for a selector."""
    clean_url = validate_local_mesh_url(url)
    clean_selector = _validate_selector(selector)
    if isinstance(max_chars, bool):
        raise ToolError("max_chars must be an integer", "INVALID_ARGUMENT")
    try:
        cap = max(100, min(int(max_chars), _MAX_SNAPSHOT_CHARS))
    except (TypeError, ValueError) as exc:
        raise ToolError("max_chars must be an integer", "INVALID_ARGUMENT") from exc
    timeout = _timeout_ms(timeout_sec)
    sync_playwright = _load_playwright()
    if sync_playwright is None:
        return ok(
            {
                "available": False,
                "url": clean_url,
                "selector": clean_selector,
                "reason": "playwright is not installed",
                "text": "",
                "char_count": 0,
                "truncated": False,
            }
        )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            _install_local_request_guard(page)
            page.goto(clean_url, wait_until="networkidle", timeout=timeout)
            _assert_page_origin_allowed(page)
            page.wait_for_selector(clean_selector, timeout=timeout)
            title = page.title()
            locator = page.locator(clean_selector)
            aria_snapshot = getattr(locator, "aria_snapshot", None)
            if callable(aria_snapshot):
                try:
                    text = aria_snapshot(timeout=timeout)
                except TypeError:
                    text = aria_snapshot()
            else:
                text = locator.inner_text(timeout=timeout)
        finally:
            browser.close()

    text = str(text or "").strip()
    truncated = len(text) > cap
    body = text[:cap]
    return ok(
        {
            "available": True,
            "url": clean_url,
            "title": title,
            "selector": clean_selector,
            "text": body,
            "char_count": len(body),
            "total_chars": len(text),
            "truncated": truncated,
        },
        truncated=truncated,
    )


def _validate_actions(actions: Any) -> list[dict[str, Any]]:
    if actions is None:
        return []
    if not isinstance(actions, list):
        raise ToolError("actions must be a list of objects", "INVALID_ACTIONS")
    if len(actions) > _MAX_ACTIONS:
        raise ToolError(
            f"at most {_MAX_ACTIONS} browser actions are allowed", "INVALID_ACTIONS"
        )
    clean: list[dict[str, Any]] = []
    for index, item in enumerate(actions):
        if not isinstance(item, dict):
            raise ToolError(f"action {index} must be an object", "INVALID_ACTIONS")
        kind = str(item.get("type") or "").strip().lower()
        if kind not in {"click", "fill", "wait"}:
            raise ToolError(
                f"action {index} type must be click, fill or wait", "INVALID_ACTIONS"
            )
        if kind == "wait":
            value = item.get("value", 1000)
            if isinstance(value, bool):
                raise ToolError(f"action {index} wait value must be milliseconds", "INVALID_ACTIONS")
            try:
                millis = int(value)
            except (TypeError, ValueError) as exc:
                raise ToolError(
                    f"action {index} wait value must be milliseconds", "INVALID_ACTIONS"
                ) from exc
            if not 0 <= millis <= 10_000:
                raise ToolError(
                    f"action {index} wait value must be 0..10000 ms", "INVALID_ACTIONS"
                )
            clean.append({"type": "wait", "value": millis})
            continue
        selector = _validate_selector(item.get("selector"), label=f"action {index} selector")
        if kind == "fill":
            value = item.get("value")
            if not isinstance(value, str) or "\x00" in value:
                raise ToolError(
                    f"action {index} fill value must be a string", "INVALID_ACTIONS"
                )
            clean.append({"type": "fill", "selector": selector, "value": value})
        else:
            clean.append({"type": "click", "selector": selector})
    return clean


@tool("exec")
def browser_console_and_network_audit(
    url: str,
    actions: list[dict[str, Any]] | None = None,
    timeout_sec: int = 30,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Load a page, run bounded UI actions and report page errors, console and failed requests."""
    clean_url = validate_local_mesh_url(url)
    clean_actions = _validate_actions(actions)
    budget = clamp_timeout(timeout_sec, 30, 120)
    timeout = int(budget * 1000)
    deadline = time.monotonic() + budget
    sync_playwright = _load_playwright()
    if sync_playwright is None:
        return ok(
            {
                "available": False,
                "url": clean_url,
                "reason": "playwright is not installed",
                "exceptions": [],
                "console_errors": [],
                "console_warnings": [],
                "failed_requests": [],
                "actions_executed": 0,
            }
        )

    exceptions: list[str] = []
    console_errors: list[str] = []
    console_warnings: list[str] = []
    failed_requests: list[dict[str, Any]] = []
    truncated_events = False

    def add_text(bucket: list[str], value: Any) -> None:
        nonlocal truncated_events
        if len(bucket) >= _MAX_AUDIT_EVENTS:
            truncated_events = True
            return
        bucket.append(str(value)[:_MAX_AUDIT_TEXT])

    def add_failed_request(response: Any) -> None:
        nonlocal truncated_events
        if int(getattr(response, "status", 0) or 0) < 400:
            return
        if len(failed_requests) >= _MAX_AUDIT_EVENTS:
            truncated_events = True
            return
        failed_requests.append(
            {
                "url": str(getattr(response, "url", ""))[:_MAX_AUDIT_TEXT],
                "status": int(getattr(response, "status", 0) or 0),
                "method": str(
                    getattr(getattr(response, "request", None), "method", "") or ""
                )[:_MAX_AUDIT_TEXT],
            }
        )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            _install_local_request_guard(page)
            page.on("pageerror", lambda error: add_text(exceptions, error))
            page.on(
                "console",
                lambda message: (
                    add_text(console_errors, message.text)
                    if getattr(message, "type", "") == "error"
                    else add_text(console_warnings, message.text)
                    if getattr(message, "type", "") in {"warning", "warn"}
                    else None
                ),
            )
            page.on("response", add_failed_request)
            page.goto(clean_url, wait_until="load", timeout=timeout)
            _assert_page_origin_allowed(page)
            executed = 0
            for action in clean_actions:
                remaining_ms = int((deadline - time.monotonic()) * 1000)
                if remaining_ms <= 0:
                    raise ToolError("browser audit timed out", "BROWSER_TIMEOUT")
                kind = action["type"]
                if kind == "click":
                    page.click(action["selector"], timeout=min(timeout, remaining_ms))
                elif kind == "fill":
                    page.fill(
                        action["selector"],
                        action["value"],
                        timeout=min(timeout, remaining_ms),
                    )
                else:
                    page.wait_for_timeout(min(int(action["value"]), remaining_ms))
                _assert_page_origin_allowed(page)
                executed += 1
            title = page.title()
        finally:
            browser.close()

    return ok(
        {
            "available": True,
            "url": clean_url,
            "title": title,
            "exceptions": exceptions,
            "console_errors": console_errors,
            "console_warnings": console_warnings,
            "failed_requests": failed_requests,
            "actions_executed": executed,
            "error_count": len(exceptions) + len(console_errors),
            "failed_request_count": len(failed_requests),
            "truncated_events": truncated_events,
        },
        truncated=truncated_events,
    )


__all__ = [
    "browser_console_and_network_audit",
    "browser_dom_snapshot",
    "browser_screenshot",
]
