"""Modular MCP tool suites for the Tim MCP bridge.

Each suite returns the shared structured envelope and declares its permission
tier (``read``, ``write`` or ``exec``). :func:`register_all_tools` is the single
registration entrypoint used by :mod:`bridge.server`.
"""

from __future__ import annotations

import functools
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..workspace import Workspace
from . import (
    blender_tools,
    browser_tools,
    build_test_tools,
    cdp_tools,
    code_intel,
    codegraph_tools,
    context_tools,
    dap_tools,
    data_web_tools,
    doc_index_tools,
    dynamic_codemode,
    env_diag_tools,
    exec_tools,
    file_edit_tools,
    git_tools,
    hardware_asset_tools,
    knowledge_graph_tools,
    lsp_tools,
    mcp_proxy_tools,
    mesh_sync_tools,
    protocol_tools,
    resilience_tools,
    runtime_tools,
    security_scan_tools,
    service_tools,
    swarm_tools,
    sys_tools,
    versioned_docs_tools,
    wayland_gui_tools,
)
from ._common import ToolPolicy, run_shutdown_hooks, tool_policy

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


MANIFEST_PATH = Path(__file__).with_name("manifest.json")
_TOOL_MODULES: dict[str, Any] = {
    "git_tools": git_tools,
    "exec_tools": exec_tools,
    "build_test_tools": build_test_tools,
    "code_intel": code_intel,
    "file_edit_tools": file_edit_tools,
    "runtime_tools": runtime_tools,
    "context_tools": context_tools,
    "sys_tools": sys_tools,
    "swarm_tools": swarm_tools,
    "data_web_tools": data_web_tools,
    "browser_tools": browser_tools,
    "mcp_proxy_tools": mcp_proxy_tools,
    "doc_index_tools": doc_index_tools,
    "service_tools": service_tools,
    "mesh_sync_tools": mesh_sync_tools,
    "env_diag_tools": env_diag_tools,
    "hardware_asset_tools": hardware_asset_tools,
    "dynamic_codemode": dynamic_codemode,
    "protocol_tools": protocol_tools,
    "lsp_tools": lsp_tools,
    "codegraph_tools": codegraph_tools,
    "dap_tools": dap_tools,
    "security_scan_tools": security_scan_tools,
    "wayland_gui_tools": wayland_gui_tools,
    "cdp_tools": cdp_tools,
    "blender_tools": blender_tools,
    "knowledge_graph_tools": knowledge_graph_tools,
    "versioned_docs_tools": versioned_docs_tools,
    "resilience_tools": resilience_tools,
}

DYNAMIC_EXPOSED_TOOL_NAMES: tuple[str, ...] = (
    "tool_search",
    "tool_describe",
    "run_code_mode",
    "task_submit",
    "task_status",
    "task_result",
    "task_cancel",
    "skills_list",
    "skills_read",
    "call_discovered_tool",
)
MCP_TOOL_EXPOSURE_MODES = ("dynamic", "full")


def resolve_exposure_mode(explicit: str | None = None) -> str:
    """Resolve dynamic vs full exposure, defaulting to dynamic above 25 tools."""
    raw = explicit if explicit is not None else os.environ.get("MCP_TOOL_EXPOSURE_MODE", "")
    mode = str(raw).strip().lower()
    if not mode:
        return "dynamic" if len(TOOL_SPECS) > 25 else "full"
    if mode not in MCP_TOOL_EXPOSURE_MODES:
        raise ValueError(
            "MCP_TOOL_EXPOSURE_MODE must be 'dynamic' or 'full', got " + repr(raw)
        )
    return mode


def _load_tool_specs() -> tuple[ToolSpec, ...]:
    """Load the shared manifest and resolve every entry to its decorated function."""
    try:
        entries = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"cannot load tool manifest {MANIFEST_PATH}: {exc}") from exc
    if not isinstance(entries, list) or not entries:
        raise RuntimeError(f"tool manifest {MANIFEST_PATH} must be a non-empty JSON list")
    specs: list[ToolSpec] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise RuntimeError(f"invalid tool manifest entry: {entry!r}")
        name = str(entry.get("name") or "")
        module_name = str(entry.get("module") or "")
        tier = str(entry.get("tier") or "")
        description = str(entry.get("description") or "")
        if not name or name in seen:
            raise RuntimeError(f"duplicate or empty tool name in manifest: {name!r}")
        if tier not in {READ_TIER, WRITE_TIER, EXEC_TIER}:
            raise RuntimeError(f"invalid tier for {name}: {tier!r}")
        module = _TOOL_MODULES.get(module_name)
        if module is None:
            raise RuntimeError(f"unknown tool module for {name}: {module_name!r}")
        fn = getattr(module, name, None)
        if not callable(fn):
            raise RuntimeError(f"tool {name!r} is not defined in {module_name}")
        if getattr(fn, "__bridge_tier__", None) != tier:
            raise RuntimeError(
                f"manifest tier {tier!r} for {name} does not match @tool tier "
                f"{getattr(fn, '__bridge_tier__', None)!r}"
            )
        if not description:
            raise RuntimeError(f"tool {name!r} needs a manifest description")
        seen.add(name)
        specs.append(
            ToolSpec(
                name=name,
                fn=fn,
                tier=tier,
                module=module_name,
                description=description,
            )
        )
    return tuple(specs)


TOOL_SPECS: tuple[ToolSpec, ...] = _load_tool_specs()

TOOL_TIERS: dict[str, str] = {spec.name: spec.tier for spec in TOOL_SPECS}
TOOL_PERMISSIONS: dict[str, str] = TOOL_TIERS
READ_TOOL_NAMES: tuple[str, ...] = tuple(
    spec.name for spec in TOOL_SPECS if spec.tier == READ_TIER
)
WRITE_TOOL_NAMES: tuple[str, ...] = tuple(
    spec.name for spec in TOOL_SPECS if spec.tier in {WRITE_TIER, EXEC_TIER}
)
SUPPORTED_TOOL_NAMES: tuple[str, ...] = tuple(spec.name for spec in TOOL_SPECS)


def cleanup_all_processes() -> None:
    """Terminate tracked processes and run protocol/session shutdown hooks."""
    runtime_tools.cleanup_all_processes()
    run_shutdown_hooks()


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
        root=workspace.scope_root,
        read_only=workspace.read_only,
        kill_switch=workspace.kill_switch,
        data_dir=workspace.data,
        write_allow=tuple(workspace.write_allow),
    )


def register_all_tools(
    mcp_server: Any,
    workspace: Workspace | None = None,
    *,
    include_write: bool = True,
    include_write_tools: bool | None = None,
    register: Callable[[Callable[..., Any]], Callable[..., Any]] | None = None,
    exposure_mode: str | None = None,
) -> list[str]:
    """Register modular tools on ``mcp_server`` and return their exposed names.

    ``include_write=False`` skips every ``write`` and ``exec`` tier tool, so a
    read-only surface never exposes them. In ``dynamic`` mode only discovery,
    code-mode, task, skills and dispatcher tools are registered up front; other
    tools stay reachable through ``call_discovered_tool``. ``full`` exposes all
    modular tools. ``MCP_TOOL_EXPOSURE_MODE`` overrides the default, which is
    ``dynamic`` when the registry has more than 25 tools.
    """
    if include_write_tools is not None:
        include_write = bool(include_write_tools)
    mode = resolve_exposure_mode(exposure_mode)
    if register is None:

        def register(fn: Callable[..., Any]) -> Callable[..., Any]:  # type: ignore[no-redef]
            registered = mcp_server.tool(name=fn.__name__, description=fn.__doc__)
            return registered(fn)

    registered_names: list[str] = []
    for spec in TOOL_SPECS:
        if mode == "dynamic" and spec.name not in DYNAMIC_EXPOSED_TOOL_NAMES:
            continue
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
                    write_allow=policy.write_allow,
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
    "DYNAMIC_EXPOSED_TOOL_NAMES",
    "EXEC_TIER",
    "MANIFEST_PATH",
    "MCP_TOOL_EXPOSURE_MODES",
    "READ_TIER",
    "READ_TOOL_NAMES",
    "SUPPORTED_TOOL_NAMES",
    "TOOL_PERMISSIONS",
    "TOOL_SPECS",
    "TOOL_TIERS",
    "WRITE_TIER",
    "WRITE_TOOL_NAMES",
    "ToolSpec",
    "cleanup_all_processes",
    "get_tool_manifest",
    "register_all_tools",
    "resolve_exposure_mode",
]
