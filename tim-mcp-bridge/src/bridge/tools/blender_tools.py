"""Headless Blender scene inspection and bounded ``bpy`` scripting tools.

Blender is an optional local binary. Every asset path is resolved inside the
workspace, child processes use ``shell=False`` with a process-group timeout and
truncated logs, and missing Blender degrades to a structured ``available: false``
result.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ._common import (
    ToolError,
    child_env,
    clamp_timeout,
    ok,
    relative_to_workspace,
    require_write_scope,
    resolve_workspace_path,
    tool,
    truncate_output,
)

_MARKER = "__MCP_BLENDER_RESULT__"
_ALLOWED_ASSET_SUFFIXES = frozenset({".blend", ".glb", ".gltf", ".obj", ".fbx"})
_MAX_SCRIPT_CHARS = 120_000
_MAX_LOG_CHARS = 20_000

_INSPECT_SCRIPT = r'''
import bpy
import json
import os
from mathutils import Vector

asset = os.environ["MCP_BLENDER_ASSET_PATH"]
ext = os.path.splitext(asset)[1].lower()
if ext == ".blend":
    bpy.ops.wm.open_mainfile(filepath=asset)
else:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=asset)
    elif ext == ".obj":
        try:
            bpy.ops.wm.obj_import(filepath=asset)
        except Exception:
            bpy.ops.import_scene.obj(filepath=asset)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=asset)
    else:
        raise RuntimeError("unsupported asset extension: " + ext)

scene = bpy.context.scene
all_objects = list(scene.objects)
objects = []
total_vertices = 0
total_polygons = 0
bbox_min = None
bbox_max = None
for obj in all_objects[:500]:
    item = {"name": obj.name, "type": obj.type}
    if obj.type == "MESH" and obj.data is not None:
        vertices = len(obj.data.vertices)
        polygons = len(obj.data.polygons)
        total_vertices += vertices
        total_polygons += polygons
        item["vertices"] = vertices
        item["polygons"] = polygons
        try:
            for corner in obj.bound_box:
                point = obj.matrix_world @ Vector(corner)
                coords = (float(point.x), float(point.y), float(point.z))
                if bbox_min is None:
                    bbox_min = list(coords)
                    bbox_max = list(coords)
                else:
                    for index in range(3):
                        bbox_min[index] = min(bbox_min[index], coords[index])
                        bbox_max[index] = max(bbox_max[index], coords[index])
        except Exception:
            pass
    objects.append(item)

materials = []
for material in list(bpy.data.materials)[:200]:
    entry = {"name": material.name}
    try:
        entry["use_nodes"] = bool(material.use_nodes)
    except Exception:
        pass
    materials.append(entry)

textures = []
for image in list(bpy.data.images)[:200]:
    item = {"name": image.name}
    try:
        item["width"] = int(image.size[0])
        item["height"] = int(image.size[1])
    except Exception:
        pass
    try:
        if image.filepath:
            item["file"] = os.path.basename(image.filepath)
    except Exception:
        pass
    textures.append(item)

armatures = []
for armature in list(bpy.data.armatures)[:100]:
    bones = [bone.name for bone in list(armature.bones)[:200]]
    armatures.append({"name": armature.name, "bone_count": len(armature.bones), "bones": bones})

cameras = []
for camera in list(bpy.data.cameras)[:100]:
    cameras.append({"name": camera.name, "lens": round(float(camera.lens), 3), "type": str(camera.type)})

lights = []
for light in list(bpy.data.lights)[:100]:
    entry = {"name": light.name, "type": str(light.type)}
    try:
        entry["energy"] = round(float(light.energy), 3)
    except Exception:
        pass
    lights.append(entry)

bbox = None
if bbox_min is not None and bbox_max is not None:
    center = [(bbox_min[i] + bbox_max[i]) / 2.0 for i in range(3)]
    size = [bbox_max[i] - bbox_min[i] for i in range(3)]
    bbox = {
        "min": [round(v, 4) for v in bbox_min],
        "max": [round(v, 4) for v in bbox_max],
        "center": [round(v, 4) for v in center],
        "size": [round(v, 4) for v in size],
    }

result = {
    "blender_version": bpy.app.version_string,
    "scene": scene.name,
    "object_count": len(all_objects),
    "objects_truncated": len(all_objects) > 500,
    "objects": objects,
    "mesh_totals": {"vertices": total_vertices, "polygons": total_polygons},
    "materials": materials,
    "textures": textures,
    "armatures": armatures,
    "cameras": cameras,
    "lights": lights,
    "world_bounding_box": bbox,
}
print("__MCP_BLENDER_RESULT__" + json.dumps(result, default=str))
'''

_RUN_BPY_WRAPPER = r'''
import bpy
import json
import os

blend_path = os.environ["MCP_BLENDER_BLEND_PATH"]
save_path = os.environ.get("MCP_BLENDER_SAVE_PATH", "")
script_path = os.environ["MCP_BLENDER_USER_SCRIPT"]

bpy.ops.wm.open_mainfile(filepath=blend_path)
with open(script_path, "r", encoding="utf-8") as handle:
    source = handle.read()
namespace = {"__name__": "__main__", "__file__": script_path, "bpy": bpy}
exec(compile(source, script_path, "exec"), namespace)
if "result" in namespace:
    print("__MCP_BLENDER_RESULT__" + json.dumps(namespace["result"], default=str))

if save_path:
    ext = os.path.splitext(save_path)[1].lower()
    if ext == ".blend":
        bpy.ops.wm.save_as_mainfile(filepath=save_path)
    elif ext in (".glb", ".gltf"):
        bpy.ops.export_scene.gltf(filepath=save_path)
    elif ext == ".obj":
        try:
            bpy.ops.wm.obj_export(filepath=save_path)
        except Exception:
            bpy.ops.export_scene.obj(filepath=save_path)
    elif ext == ".fbx":
        bpy.ops.export_scene.fbx(filepath=save_path)
    else:
        raise RuntimeError("unsupported save extension: " + ext)
'''


def _find_blender() -> str | None:
    return shutil.which("blender")


def _resolve_asset_path(raw: Any) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ToolError("asset path must be a non-empty string", "INVALID_PATH")
    target = resolve_workspace_path(raw, must_exist=True, allow_root=False)
    if not target.is_file():
        raise ToolError("asset path must be a file", "INVALID_PATH")
    if target.suffix.lower() not in _ALLOWED_ASSET_SUFFIXES:
        raise ToolError(
            "asset must be one of: " + ", ".join(sorted(_ALLOWED_ASSET_SUFFIXES)),
            "UNSUPPORTED_FILE",
        )
    return target


def _resolve_save_path(raw: Any) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ToolError("save_output_path must be a non-empty string", "INVALID_PATH")
    target = resolve_workspace_path(raw, must_exist=False, allow_root=False)
    if target.suffix.lower() not in _ALLOWED_ASSET_SUFFIXES:
        raise ToolError(
            "save_output_path must be one of: " + ", ".join(sorted(_ALLOWED_ASSET_SUFFIXES)),
            "UNSUPPORTED_FILE",
        )
    require_write_scope(target, allow_artifacts=True)
    if target.exists() and target.is_dir():
        raise ToolError("save_output_path is a directory", "INVALID_PATH")
    return target


def _write_temp_script(source: str) -> Path:
    fd, name = tempfile.mkstemp(prefix="mcp-blender-", suffix=".py")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(source)
    except Exception:
        try:
            os.unlink(name)
        except OSError:
            pass
        raise
    return Path(name)


def _run_blender(
    wrapper_path: Path,
    asset_env: dict[str, str],
    *,
    timeout_sec: float,
    max_output_chars: int = _MAX_LOG_CHARS,
) -> dict[str, Any]:
    blender = _find_blender()
    if blender is None:
        return {"missing": True, "exit_code": None, "stdout": "", "stderr": "blender was not found", "timed_out": False, "truncated": False}
    argv = [
        blender,
        "--background",
        "--factory-startup",
        "--python-exit-code",
        "1",
        "--python",
        str(wrapper_path),
    ]
    stdout_path: Path | None = None
    stderr_path: Path | None = None
    timed_out = False
    exit_code: int | None = None
    try:
        out_fd, out_name = tempfile.mkstemp(prefix="mcp-blender-out-")
        stdout_path = Path(out_name)
        err_fd, err_name = tempfile.mkstemp(prefix="mcp-blender-err-")
        stderr_path = Path(err_name)
        with os.fdopen(out_fd, "wb") as out_handle, os.fdopen(err_fd, "wb") as err_handle:
            proc = subprocess.Popen(  # noqa: S603 - shell=False and resolved argv
                argv,
                stdout=out_handle,
                stderr=err_handle,
                env=child_env(asset_env),
                start_new_session=True,
                shell=False,
            )
            try:
                exit_code = proc.wait(timeout=max(0.1, float(timeout_sec)))
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        limit = max_output_chars * 4 + 1
        raw_out = stdout_path.read_bytes()[:limit]
        raw_err = stderr_path.read_bytes()[:limit]
        stdout, cut_out = truncate_output(raw_out, max_output_chars)
        stderr, cut_err = truncate_output(raw_err, max_output_chars)
        return {
            "missing": False,
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
            "timed_out": timed_out,
            "truncated": bool(cut_out or cut_err),
        }
    except FileNotFoundError:
        return {"missing": True, "exit_code": None, "stdout": "", "stderr": "blender was not found", "timed_out": False, "truncated": False}
    finally:
        for path in (stdout_path, stderr_path):
            if path is not None:
                try:
                    path.unlink()
                except OSError:
                    pass


def _extract_marker(stdout: str) -> tuple[dict[str, Any] | None, str]:
    """Return the last marker JSON object and stdout with marker lines removed."""
    marker_result: dict[str, Any] | None = None
    kept: list[str] = []
    for line in stdout.splitlines():
        if line.startswith(_MARKER):
            payload = line[len(_MARKER) :].strip()
            try:
                parsed = json.loads(payload)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                marker_result = parsed
            continue
        kept.append(line)
    return marker_result, "\n".join(kept)[: _MAX_LOG_CHARS]


@tool("read")
def blender_inspect_scene(
    blend_or_asset_path: str,
    timeout_sec: int = 60,
) -> dict[str, Any]:
    """Inspect a workspace Blender scene or asset headlessly and return structured metadata."""
    asset = _resolve_asset_path(blend_or_asset_path)
    timeout = clamp_timeout(timeout_sec, default=60, maximum=300)
    if _find_blender() is None:
        return ok(
            {
                "available": False,
                "path": relative_to_workspace(asset),
                "reason": "blender is not installed",
                "objects": [],
            }
        )
    wrapper = _write_temp_script(_INSPECT_SCRIPT)
    try:
        run = _run_blender(
            wrapper,
            {"MCP_BLENDER_ASSET_PATH": str(asset)},
            timeout_sec=timeout,
        )
    finally:
        try:
            wrapper.unlink()
        except OSError:
            pass
    if run["missing"]:
        return ok(
            {
                "available": False,
                "path": relative_to_workspace(asset),
                "reason": "blender is not installed",
                "objects": [],
            }
        )
    if run["timed_out"]:
        raise ToolError("blender scene inspection timed out", "TIMEOUT")
    if run["exit_code"] != 0:
        detail = run["stderr"].strip() or run["stdout"].strip() or "unknown error"
        raise ToolError(f"blender inspection failed: {detail[:500]}", "BLENDER_FAILED")
    parsed, logs = _extract_marker(run["stdout"])
    if parsed is None:
        detail = run["stderr"].strip() or logs.strip() or "no inspection output"
        raise ToolError(f"blender inspection failed: {detail[:500]}", "BLENDER_FAILED")
    truncated = bool(run["truncated"] or parsed.get("objects_truncated"))
    return ok(
        {
            "available": True,
            "path": relative_to_workspace(asset),
            "blender_version": parsed.get("blender_version"),
            "scene": parsed.get("scene"),
            "object_count": parsed.get("object_count", 0),
            "objects_truncated": bool(parsed.get("objects_truncated")),
            "objects": parsed.get("objects") or [],
            "mesh_totals": parsed.get("mesh_totals") or {},
            "materials": parsed.get("materials") or [],
            "textures": parsed.get("textures") or [],
            "armatures": parsed.get("armatures") or [],
            "cameras": parsed.get("cameras") or [],
            "lights": parsed.get("lights") or [],
            "world_bounding_box": parsed.get("world_bounding_box"),
            "stdout": logs,
            "stderr": run["stderr"],
            "truncated": truncated,
        },
        truncated=truncated,
    )


@tool("exec")
def blender_run_bpy(
    blend_path: str,
    python_script: str,
    save_output_path: str | None = None,
    timeout_sec: int = 120,
    *,
    approve: bool = False,
) -> dict[str, Any]:
    """Run a bounded bpy script in headless Blender against a workspace scene."""
    blend = _resolve_asset_path(blend_path)
    if not isinstance(python_script, str) or not python_script.strip():
        raise ToolError("python_script must be a non-empty string", "INVALID_ARGUMENT")
    if "\x00" in python_script or len(python_script) > _MAX_SCRIPT_CHARS:
        raise ToolError("python_script is invalid or too long", "INVALID_ARGUMENT")
    timeout = clamp_timeout(timeout_sec, default=120, maximum=300)
    output: Path | None = None
    if save_output_path is not None and str(save_output_path).strip():
        output = _resolve_save_path(save_output_path)
    if _find_blender() is None:
        return ok(
            {
                "available": False,
                "blend_path": relative_to_workspace(blend),
                "saved_path": relative_to_workspace(output) if output is not None else None,
                "reason": "blender is not installed",
                "json_output": None,
            }
        )
    wrapper = _write_temp_script(_RUN_BPY_WRAPPER)
    user_script = _write_temp_script(python_script)
    try:
        env = {
            "MCP_BLENDER_BLEND_PATH": str(blend),
            "MCP_BLENDER_USER_SCRIPT": str(user_script),
        }
        if output is not None:
            env["MCP_BLENDER_SAVE_PATH"] = str(output)
            output.parent.mkdir(parents=True, exist_ok=True)
        run = _run_blender(wrapper, env, timeout_sec=timeout)
    finally:
        for path in (wrapper, user_script):
            try:
                path.unlink()
            except OSError:
                pass
    if run["missing"]:
        return ok(
            {
                "available": False,
                "blend_path": relative_to_workspace(blend),
                "saved_path": relative_to_workspace(output) if output is not None else None,
                "reason": "blender is not installed",
                "json_output": None,
            }
        )
    if run["timed_out"]:
        raise ToolError("blender bpy run timed out", "TIMEOUT")
    if run["exit_code"] != 0:
        detail = run["stderr"].strip() or run["stdout"].strip() or "unknown error"
        raise ToolError(f"blender bpy run failed: {detail[:500]}", "BLENDER_FAILED")
    parsed, logs = _extract_marker(run["stdout"])
    saved_bytes: int | None = None
    if output is not None:
        if not output.is_file():
            raise ToolError(
                "blender did not save the requested output path", "BLENDER_FAILED"
            )
        saved_bytes = output.stat().st_size
    truncated = bool(run["truncated"])
    return ok(
        {
            "available": True,
            "blend_path": relative_to_workspace(blend),
            "saved_path": relative_to_workspace(output) if output is not None else None,
            "saved_bytes": saved_bytes,
            "json_output": parsed,
            "stdout": logs,
            "stderr": run["stderr"],
            "exit_code": run["exit_code"],
            "truncated": truncated,
        },
        truncated=truncated,
    )


__all__ = ["blender_inspect_scene", "blender_run_bpy"]
