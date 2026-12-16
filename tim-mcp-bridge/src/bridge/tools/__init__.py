"""Modular MCP tool suites for the Tim MCP bridge.

Each suite returns the shared structured envelope and declares its permission
tier (``read``, ``write`` or ``exec``). :func:`register_all_tools` is the single
registration entrypoint used by :mod:`bridge.server`.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass
from typing import Any, Callable

from ..workspace import Workspace
from . import code_intel, data_web_tools, exec_tools, git_tools, swarm_tools, sys_tools
from ._common import ToolPolicy, tool_policy

READ_TIER = "read"
WRITE_TIER = "write"
EXEC_TIER = "exec"


@dataclass(frozen=True)
class ToolSpec:
    """One registrable MCP tool and its metadata."""

    name: str
    fn: Callable[..., Any]
    tier: str
    module: str
    description: str


def _spec(name: str, fn: Callable[..., Any], tier: str, module: str) -> ToolSpec:
    return ToolSpec(
        name=name,
        fn=fn,
        tier=tier,
        module=module,
        description=(fn.__doc__ or "").strip().splitlines()[0] if fn.__doc__ else "",
    )


TOOL_SPECS: tuple[ToolSpec, ...] = (
    # git suite
    _spec("git_status", git_tools.git_status, READ_TIER, "git_tools"),
    _spec("git_diff", git_tools.git_diff, READ_TIER, "git_tools"),
    _spec("git_log", git_tools.git_log, READ_TIER, "git_tools"),
    _spec("git_blame", git_tools.git_blame, READ_TIER, "git_tools"),
    _spec("git_branch_create", git_tools.git_branch_create, WRITE_TIER, "git_tools"),
    _spec("git_worktree_add", git_tools.git_worktree_add, WRITE_TIER, "git_tools"),
    _spec("git_worktree_remove", git_tools.git_worktree_remove, WRITE_TIER, "git_tools"),
    _spec("git_stage_and_commit", git_tools.git_stage_and_commit, WRITE_TIER, "git_tools"),
    # exec suite
    _spec("run_pytest", exec_tools.run_pytest, EXEC_TIER, "exec_tools"),
    _spec("run_linter", exec_tools.run_linter, EXEC_TIER, "exec_tools"),
    _spec("run_allowlisted_cmd", exec_tools.run_allowlisted_cmd, EXEC_TIER, "exec_tools"),
    # code intelligence suite
    _spec("ripgrep_search", code_intel.ripgrep_search, READ_TIER, "code_intel"),
    _spec("ast_outline", code_intel.ast_outline, READ_TIER, "code_intel"),
    _spec("patch_file", code_intel.patch_file, WRITE_TIER, "code_intel"),
    # system suite
    _spec("gpu_telemetry", sys_tools.gpu_telemetry, READ_TIER, "sys_tools"),
    _spec("tailscale_status", sys_tools.tailscale_status, READ_TIER, "sys_tools"),
    _spec("port_and_process_check", sys_tools.port_and_process_check, READ_TIER, "sys_tools"),
    # swarm suite
    _spec("list_local_models", swarm_tools.list_local_models, READ_TIER, "swarm_tools"),
    _spec("delegate_to_worker", swarm_tools.delegate_to_worker, EXEC_TIER, "swarm_tools"),
    # data / web suite
    _spec("memory_search", data_web_tools.memory_search, READ_TIER, "data_web_tools"),
    _spec("sqlite_query", data_web_tools.sqlite_query, READ_TIER, "data_web_tools"),
    _spec("fetch_url_markdown", data_web_tools.fetch_url_markdown, READ_TIER, "data_web_tools"),
    _spec("memory_upsert", data_web_tools.memory_upsert, WRITE_TIER, "data_web_tools"),
)

TOOL_TIERS: dict[str, str] = {spec.name: spec.tier for spec in TOOL_SPECS}
READ_TOOL_NAMES: tuple[str, ...] = tuple(
    spec.name for spec in TOOL_SPECS if spec.tier == READ_TIER
)
WRITE_TOOL_NAMES: tuple[str, ...] = tuple(
    spec.name for spec in TOOL_SPECS if spec.tier in {WRITE_TIER, EXEC_TIER}
)
SUPPORTED_TOOL_NAMES: tuple[str, ...] = tuple(spec.name for spec in TOOL_SPECS)


def get_tool_manifest() -> list[dict[str, str]]:
    """Return the unified tool-tier manifest as JSON-serializable records."""
    return [
        {
            "name": spec.name,
            "module": spec.module,
            "tier": spec.tier,
            "description": spec.description,
        }
        for spec in TOOL_SPECS
    ]


def _policy_from_workspace(workspace: Workspace) -> ToolPolicy:
    return ToolPolicy(
        root=workspace.root,
        read_only=workspace.read_only,
        kill_switch=workspace.kill_switch,
        data_dir=workspace.data,
    )


def register_all_tools(
    mcp_server: Any,
    workspace: Workspace | None = None,
    *,
    include_write: bool = True,
    include_write_tools: bool | None = None,
    register: Callable[[Callable[..., Any]], Callable[..., Any]] | None = None,
) -> list[str]:
    """Register every modular tool on ``mcp_server`` and return their names.

    ``include_write=False`` skips every ``write`` and ``exec`` tier tool, so a
    read-only surface never exposes them. Registration goes through ``register``
    when supplied (the bridge server uses it for annotations and error wrapping).
    """
    if include_write_tools is not None:
        include_write = bool(include_write_tools)
    if register is None:

        def register(fn: Callable[..., Any]) -> Callable[..., Any]:  # type: ignore[no-redef]
            registered = mcp_server.tool(name=fn.__name__, description=fn.__doc__)
            return registered(fn)

    registered_names: list[str] = []
    for spec in TOOL_SPECS:
        if spec.tier in {WRITE_TIER, EXEC_TIER} and not include_write:
            continue

        def make_call(
            tool_spec: ToolSpec = spec,
        ) -> Callable[..., Any]:
            @functools.wraps(tool_spec.fn)
            def call(*args: Any, **kwargs: Any) -> dict[str, Any]:
                if workspace is None:
                    return tool_spec.fn(*args, **kwargs)
                policy = _policy_from_workspace(workspace)
                with tool_policy(
                    root=policy.root,
                    read_only=policy.read_only,
                    kill_switch=policy.kill_switch,
                    data_dir=policy.data_dir,
                ):
                    return tool_spec.fn(*args, **kwargs)

            call.__name__ = tool_spec.name
            call.__qualname__ = tool_spec.name
            call.__doc__ = tool_spec.fn.__doc__
            return call

        register(make_call())
        registered_names.append(spec.name)
    return registered_names


__all__ = [
    "EXEC_TIER",
    "READ_TIER",
    "READ_TOOL_NAMES",
    "SUPPORTED_TOOL_NAMES",
    "TOOL_SPECS",
    "TOOL_TIERS",
    "WRITE_TIER",
    "WRITE_TOOL_NAMES",
    "ToolSpec",
    "get_tool_manifest",
    "register_all_tools",
]
