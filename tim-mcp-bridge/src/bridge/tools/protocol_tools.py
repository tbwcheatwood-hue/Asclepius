"""MCP protocol extension tools: async tasks, UI widgets and workspace skills.

All tools use the shared response envelope and permission tiers. Async task
submissions are gated at submit time and again when the target tool executes
under the captured workspace policy, so indirect calls pass through the same
write/read-only checks and audit logger as direct calls.
"""

from __future__ import annotations

from typing import Any

from ..protocol import extensions
from ._common import (
    TOOL_REGISTRY,
    ToolError,
    current_policy,
    guard_tool,
    ok,
    register_shutdown_hook,
    tool,
)

register_shutdown_hook(extensions.shutdown_tasks)


def _as_tool_error(exc: extensions.ProtocolError) -> ToolError:
    return ToolError(exc.message, exc.code)


def _resolve_target_tool(tool_name: Any) -> dict[str, Any]:
    if not isinstance(tool_name, str) or not tool_name.strip():
        raise ToolError("tool_name must be a non-empty string", "INVALID_TOOL_NAME")
    clean_name = tool_name.strip()
    spec = TOOL_REGISTRY.get(clean_name)
    if spec is None:
        # The registry is populated when bridge.tools loads. Importing the
        # package lazily covers direct submodule imports in tests and scripts.
        try:
            from . import TOOL_SPECS
        except Exception:  # noqa: BLE001 - registry fallback only
            TOOL_SPECS = ()  # type: ignore[assignment]
        for candidate in TOOL_SPECS:
            if getattr(candidate, "name", None) == clean_name:
                spec = TOOL_REGISTRY.get(clean_name) or {
                    "name": candidate.name,
                    "tier": candidate.tier,
                    "func": candidate.fn,
                }
                break
    if not isinstance(spec, dict) or not callable(spec.get("func")):
        raise ToolError(f"unknown tool: {clean_name}", "TOOL_NOT_FOUND")
    return spec


def _policy_snapshot() -> dict[str, Any]:
    policy = current_policy()
    return {
        "root": str(policy.root),
        "read_only": bool(policy.read_only),
        "kill_switch": bool(policy.kill_switch),
        "data_dir": str(policy.data_dir) if policy.data_dir is not None else None,
        "write_allow": list(policy.write_allow) if policy.write_allow is not None else None,
    }


@tool("read", tags=("tasks", "protocol", "skills", "ui"))
def task_status(task_id: str | None = None, include_completed: bool = False) -> dict[str, Any]:
    """Return one durable task's state/progress or list active tasks."""
    if not isinstance(include_completed, bool):
        raise ToolError("include_completed must be a boolean", "INVALID_ARGUMENT")
    try:
        if task_id is None:
            data = extensions.list_tasks(include_completed=include_completed)
        else:
            data = extensions.get_task(task_id)
    except extensions.ProtocolError as exc:
        raise _as_tool_error(exc) from exc
    return ok(data)


@tool("read", tags=("tasks", "protocol", "skills", "ui"))
def task_result(task_id: str, max_chars: int = 24000) -> dict[str, Any]:
    """Return a completed task's result payload or error details with a size cap."""
    if not isinstance(task_id, str) or not task_id.strip():
        raise ToolError("task_id must be a non-empty string", "INVALID_TASK_ID")
    try:
        data, truncated = extensions.get_task_result(task_id, max_chars=max_chars)
    except extensions.ProtocolError as exc:
        raise _as_tool_error(exc) from exc
    return ok(data, truncated=truncated)


@tool("exec", tags=("tasks", "protocol", "skills", "ui"))
def task_submit(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    label: str | None = None,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Validate permission, queue an async tool call and return its durable task_id."""
    spec = _resolve_target_tool(tool_name)
    clean_name = tool_name.strip()
    tier = str(spec.get("tier") or "read")
    guard_tool(tier, clean_name)
    if arguments is not None and not isinstance(arguments, dict):
        raise ToolError("arguments must be a JSON object", "INVALID_ARGUMENTS")
    clean_args = dict(arguments or {})
    if tier in {"write", "exec"} and clean_args.get("approve") is not True:
        raise ToolError(
            f"{clean_name} changes state; repeat with approve=true in arguments",
            "APPROVAL_REQUIRED",
        )
    try:
        data = extensions.submit_task(
            clean_name,
            clean_args,
            label,
            policy_snapshot=_policy_snapshot(),
        )
    except extensions.ProtocolError as exc:
        raise _as_tool_error(exc) from exc
    return ok(data)


@tool("exec", tags=("tasks", "protocol", "skills", "ui"))
def task_cancel(task_id: str, *, approve: bool = False) -> dict[str, Any]:
    """Cancel a queued or running durable task and signal its worker."""
    if not isinstance(task_id, str) or not task_id.strip():
        raise ToolError("task_id must be a non-empty string", "INVALID_TASK_ID")
    try:
        data = extensions.cancel_task(task_id)
    except extensions.ProtocolError as exc:
        raise _as_tool_error(exc) from exc
    return ok(data)


@tool("read", tags=("tasks", "protocol", "skills", "ui"))
def ui_emit_widget(widget_type: str, title: str, payload: Any) -> dict[str, Any]:
    """Emit a sanitized io.modelcontextprotocol/ui descriptor for interactive panels."""
    try:
        descriptor = extensions.build_ui_descriptor(widget_type, title, payload)
    except extensions.ProtocolError as exc:
        raise _as_tool_error(exc) from exc
    return ok(descriptor)


@tool("read", tags=("skills", "protocol", "playbooks", "tasks", "ui"))
def skills_list() -> dict[str, Any]:
    """List safe workspace Markdown skills from .mcp_skills/."""
    try:
        data = extensions.skills_list()
    except extensions.ProtocolError as exc:
        raise _as_tool_error(exc) from exc
    return ok(data)


@tool("read", tags=("skills", "protocol", "playbooks"))
def skills_read(skill_name: str, include_assets: bool = False) -> dict[str, Any]:
    """Read one workspace skill's metadata/instructions and optional safe assets."""
    if not isinstance(include_assets, bool):
        raise ToolError("include_assets must be a boolean", "INVALID_ARGUMENT")
    try:
        result = extensions.skills_read(skill_name, include_assets=include_assets)
    except extensions.ProtocolError as exc:
        raise _as_tool_error(exc) from exc
    return ok(result["data"], truncated=bool(result.get("truncated", False)))
