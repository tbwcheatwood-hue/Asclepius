"""Hardware and binary asset inspection tools for the Tim MCP bridge.

Read-only helpers that parse media/3D asset headers without returning raw binary
blobs, and discover serial and USB devices from the operating system.
"""

from __future__ import annotations

import json
import os
import shutil
import struct
import sys
from pathlib import Path
from typing import Any

from ._common import (
    ToolError,
    ok,
    relative_to_workspace,
    resolve_workspace_path,
    run_command,
    tool,
)

MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_OBJ_BYTES = 8 * 1024 * 1024
MAX_FFPROBE_CHARS = 200_000

SYS_USB_DEVICES = Path("/sys/bus/usb/devices")
SYS_TTY_ROOT = Path("/sys/class/tty")
DEV_ROOT = Path("/dev")
SERIAL_BY_ID_DIR = Path("/dev/serial/by-id")


def _read_text_file(path: Path, limit: int = 512) -> str | None:
    try:
        with path.open("rb") as handle:
            raw = handle.read(limit)
    except OSError:
        return None
    text = raw.decode("utf-8", "replace").strip().strip("\x00")
    return text or None


def _usb_attrs_from_dir(directory: Path) -> dict[str, str | None]:
    return {
        "vid": _read_text_file(directory / "idVendor"),
        "pid": _read_text_file(directory / "idProduct"),
        "manufacturer": _read_text_file(directory / "manufacturer"),
        "product": _read_text_file(directory / "product"),
    }


def _usb_info_for_tty(name: str) -> dict[str, str | None]:
    """Walk up from /sys/class/tty/<name>/device looking for USB attributes."""
    base = SYS_TTY_ROOT / name / "device"
    attrs: dict[str, str | None] = {
        "vid": None,
        "pid": None,
        "manufacturer": None,
        "product": None,
    }
    try:
        current = base.resolve()
    except OSError:
        return attrs
    for _ in range(8):
        found = _usb_attrs_from_dir(current)
        if found["vid"] or found["pid"]:
            attrs.update(found)
            break
        if current.parent == current:
            break
        current = current.parent
    return attrs


def _pyserial_ports() -> list[dict[str, Any]] | None:
    """Enumerate serial ports through pyserial when the optional package exists."""
    try:
        from serial.tools import list_ports  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - optional dependency
        return None
    ports: list[dict[str, Any]] = []
    try:
        for port in list_ports.comports():
            vid = getattr(port, "vid", None)
            pid = getattr(port, "pid", None)
            ports.append(
                {
                    "device": str(getattr(port, "device", "") or ""),
                    "by_id": None,
                    "vid": f"{int(vid):04x}" if isinstance(vid, int) else None,
                    "pid": f"{int(pid):04x}" if isinstance(pid, int) else None,
                    "manufacturer": getattr(port, "manufacturer", None),
                    "product": getattr(port, "product", None),
                }
            )
    except Exception:  # noqa: BLE001 - optional dependency failure
        return None
    return ports


def _windows_registry_ports() -> list[dict[str, Any]]:
    """Fallback COM port enumeration through the Windows registry."""
    if os.name != "nt":  # pragma: no cover - platform specific
        return []
    try:
        import winreg  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - optional platform module
        return []
    ports: list[dict[str, Any]] = []
    try:  # pragma: no cover - platform specific
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM"
        ) as key:
            index = 0
            while True:
                try:
                    _name, value, _kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                if value:
                    ports.append(
                        {
                            "device": str(value),
                            "by_id": None,
                            "vid": None,
                            "pid": None,
                            "manufacturer": None,
                            "product": None,
                        }
                    )
    except OSError:
        return ports
    return ports


def _linux_serial_ports() -> tuple[list[dict[str, Any]], bool]:
    """Read Linux tty/sysfs serial information without optional dependencies."""
    by_id: dict[str, str] = {}
    try:
        if SERIAL_BY_ID_DIR.is_dir():
            for entry in sorted(SERIAL_BY_ID_DIR.iterdir()):
                try:
                    target = entry.resolve()
                except OSError:
                    continue
                by_id[target.name] = entry.name
    except OSError:
        pass

    device_paths: list[Path] = []
    try:
        if DEV_ROOT.is_dir():
            for pattern in ("ttyUSB*", "ttyACM*"):
                device_paths.extend(sorted(DEV_ROOT.glob(pattern)))
    except OSError:
        pass

    ports: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in device_paths:
        name = path.name
        if name in seen:
            continue
        seen.add(name)
        attrs = _usb_info_for_tty(name)
        ports.append(
            {
                "device": str(path),
                "by_id": by_id.get(name),
                "vid": attrs["vid"],
                "pid": attrs["pid"],
                "manufacturer": attrs["manufacturer"],
                "product": attrs["product"],
            }
        )
    sysfs_present = SYS_TTY_ROOT.is_dir() or SYS_USB_DEVICES.is_dir()
    return ports, sysfs_present


def _linux_usb_devices() -> list[dict[str, Any]]:
    devices: list[dict[str, Any]] = []
    try:
        entries = sorted(SYS_USB_DEVICES.iterdir()) if SYS_USB_DEVICES.is_dir() else []
    except OSError:
        entries = []
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        attrs = _usb_attrs_from_dir(entry)
        if not attrs["vid"] and not attrs["pid"]:
            continue
        devices.append({"name": entry.name, **attrs})
    return devices


@tool("read")
def serial_and_usb_devices() -> dict[str, Any]:
    """Enumerate active serial interfaces and USB devices with VID/PID details."""
    platform = sys.platform
    ports: list[dict[str, Any]] = []
    usb_devices: list[dict[str, Any]] = []
    reason: str | None = None

    if os.name != "nt":
        ports, sysfs_present = _linux_serial_ports()
        usb_devices = _linux_usb_devices()
        pyserial = _pyserial_ports()
        if pyserial:
            existing = {str(item.get("device")) for item in ports}
            for item in pyserial:
                if str(item.get("device")) not in existing:
                    ports.append(item)
        elif not sysfs_present and not ports and pyserial is None:
            reason = "sysfs USB/tty roots and pyserial are unavailable"
        available = bool(ports or usb_devices or sysfs_present or pyserial is not None)
    else:  # pragma: no cover - platform specific
        pyserial = _pyserial_ports()
        ports = pyserial or _windows_registry_ports()
        available = pyserial is not None or bool(ports)
        if not available:
            reason = "pyserial and Windows serial registry are unavailable"

    data: dict[str, Any] = {
        "available": available,
        "platform": platform,
        "serial_ports": ports,
        "usb_devices": usb_devices,
        "count": len(ports),
        "usb_count": len(usb_devices),
    }
    if reason:
        data["reason"] = reason
    return ok(data)


# -- binary asset inspection -------------------------------------------------
def _file_head(path: Path, size: int = 32) -> bytes:
    try:
        with path.open("rb") as handle:
            return handle.read(size)
    except OSError as exc:
        raise ToolError(f"cannot read asset: {exc}", "READ_FAILED") from exc


def _summarize_gltf(document: Any, fmt: str, version: Any = None) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise ToolError("glTF document must be a JSON object", "INVALID_ASSET")
    meshes = document.get("meshes") if isinstance(document.get("meshes"), list) else []
    nodes = document.get("nodes") if isinstance(document.get("nodes"), list) else []
    materials = (
        document.get("materials") if isinstance(document.get("materials"), list) else []
    )
    accessors = (
        document.get("accessors") if isinstance(document.get("accessors"), list) else []
    )

    def accessor(index: Any) -> dict[str, Any] | None:
        if isinstance(index, int) and 0 <= index < len(accessors):
            item = accessors[index]
            if isinstance(item, dict):
                return item
        return None

    vertex_estimate = 0
    triangle_estimate = 0
    bbox_min: list[float] | None = None
    bbox_max: list[float] | None = None
    for mesh in meshes:
        if not isinstance(mesh, dict):
            continue
        primitives = mesh.get("primitives")
        if not isinstance(primitives, list):
            continue
        for primitive in primitives:
            if not isinstance(primitive, dict):
                continue
            attributes = primitive.get("attributes")
            if not isinstance(attributes, dict):
                attributes = {}
            pos_acc = accessor(attributes.get("POSITION"))
            pos_count = 0
            if pos_acc is not None:
                count = pos_acc.get("count")
                if isinstance(count, int) and count > 0:
                    pos_count = count
                    vertex_estimate += count
                raw_min = pos_acc.get("min")
                raw_max = pos_acc.get("max")
                if isinstance(raw_min, list) and isinstance(raw_max, list):
                    try:
                        mins = [float(item) for item in raw_min[:3]]
                        maxs = [float(item) for item in raw_max[:3]]
                    except (TypeError, ValueError):
                        mins, maxs = [], []
                    if mins and maxs:
                        if bbox_min is None or bbox_max is None:
                            bbox_min, bbox_max = list(mins), list(maxs)
                        else:
                            bbox_min = [
                                min(a, b) for a, b in zip(bbox_min, mins)
                            ]
                            bbox_max = [
                                max(a, b) for a, b in zip(bbox_max, maxs)
                            ]
            idx_acc = accessor(primitive.get("indices"))
            if idx_acc is not None:
                idx_count = idx_acc.get("count")
                if isinstance(idx_count, int) and idx_count > 0:
                    triangle_estimate += idx_count // 3
                    continue
            if pos_count:
                triangle_estimate += pos_count // 3

    asset = document.get("asset") if isinstance(document.get("asset"), dict) else {}
    bounding_box = (
        {"min": bbox_min, "max": bbox_max}
        if bbox_min is not None and bbox_max is not None
        else None
    )
    return {
        "format": fmt,
        "version": version if version is not None else asset.get("version"),
        "mesh_count": len(meshes),
        "node_count": len(nodes),
        "material_count": len(materials),
        "vertex_estimate": vertex_estimate,
        "triangle_estimate": triangle_estimate,
        "bounding_box": bounding_box,
        "generator": asset.get("generator"),
    }


def _inspect_glb(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            header = handle.read(12)
            if len(header) < 12:
                raise ToolError("truncated GLB header", "INVALID_ASSET")
            magic, version, total_length = struct.unpack("<4sII", header)
            if magic != b"glTF":
                raise ToolError("invalid GLB magic", "INVALID_ASSET")
            chunk_header = handle.read(8)
            if len(chunk_header) < 8:
                raise ToolError("truncated GLB JSON chunk header", "INVALID_ASSET")
            chunk_length, chunk_type = struct.unpack("<I4s", chunk_header)
            if chunk_type != b"JSON":
                raise ToolError("GLB first chunk is not JSON", "INVALID_ASSET")
            if chunk_length > MAX_JSON_BYTES:
                raise ToolError("GLB JSON chunk is too large", "INVALID_ASSET")
            payload = handle.read(chunk_length)
    except OSError as exc:
        raise ToolError(f"cannot read GLB file: {exc}", "READ_FAILED") from exc
    if len(payload) < chunk_length:
        raise ToolError("truncated GLB JSON payload", "INVALID_ASSET")
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ToolError(f"invalid GLB JSON chunk: {exc}", "INVALID_ASSET") from exc
    data = _summarize_gltf(document, "glb", version)
    data["byte_length"] = total_length
    return data


def _inspect_gltf(path: Path) -> dict[str, Any]:
    try:
        if path.stat().st_size > MAX_JSON_BYTES:
            raise ToolError("glTF JSON file is too large to inspect", "INVALID_ASSET")
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ToolError(f"cannot read glTF file: {exc}", "READ_FAILED") from exc
    except UnicodeDecodeError as exc:
        raise ToolError(f"glTF file is not UTF-8 JSON: {exc}", "INVALID_ASSET") from exc
    try:
        document = json.loads(text)
    except ValueError as exc:
        raise ToolError(f"invalid glTF JSON: {exc}", "INVALID_ASSET") from exc
    return _summarize_gltf(document, "gltf")


def _inspect_obj(path: Path) -> dict[str, Any]:
    try:
        if path.stat().st_size > MAX_OBJ_BYTES:
            raise ToolError("OBJ file is too large to inspect", "INVALID_ASSET")
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ToolError(f"cannot read OBJ file: {exc}", "READ_FAILED") from exc

    vertices = 0
    faces = 0
    triangles = 0
    objects = 0
    groups = 0
    materials: list[str] = []
    material_libraries: list[str] = []
    mins = [float("inf")] * 3
    maxs = [float("-inf")] * 3
    seen_coord = False

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        keyword = parts[0]
        if keyword == "v" and len(parts) >= 4:
            try:
                coords = [float(parts[1]), float(parts[2]), float(parts[3])]
            except ValueError:
                continue
            vertices += 1
            seen_coord = True
            for index, value in enumerate(coords):
                mins[index] = min(mins[index], value)
                maxs[index] = max(maxs[index], value)
        elif keyword == "f" and len(parts) >= 4:
            faces += 1
            triangles += max(0, len(parts) - 3)
        elif keyword == "o":
            objects += 1
        elif keyword == "g":
            groups += 1
        elif keyword == "usemtl" and len(parts) >= 2:
            name = " ".join(parts[1:])
            if name not in materials:
                materials.append(name)
        elif keyword == "mtllib" and len(parts) >= 2:
            name = " ".join(parts[1:])
            if name not in material_libraries:
                material_libraries.append(name)

    mesh_count = objects or groups or (1 if faces else 0)
    return {
        "format": "obj",
        "mesh_count": mesh_count,
        "object_count": objects,
        "group_count": groups,
        "vertex_count": vertices,
        "face_count": faces,
        "triangle_estimate": triangles,
        "bounding_box": (
            {"min": mins, "max": maxs} if seen_coord else None
        ),
        "materials": materials,
        "material_libraries": material_libraries,
    }


def _merge_ffprobe_audio(path: Path, data: dict[str, Any]) -> dict[str, Any]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return data
    result = run_command(
        [
            ffprobe,
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        timeout_sec=15,
        max_output_chars=MAX_FFPROBE_CHARS,
    )
    if result.get("missing") or result.get("exit_code") != 0:
        return data
    try:
        payload = json.loads(result.get("stdout") or "{}")
    except ValueError:
        return data
    if not isinstance(payload, dict):
        return data
    stream = None
    streams = payload.get("streams")
    if isinstance(streams, list):
        stream = next((item for item in streams if isinstance(item, dict)), None)
    fmt = payload.get("format") if isinstance(payload.get("format"), dict) else {}
    if isinstance(stream, dict):
        if data.get("sample_rate") is None:
            try:
                data["sample_rate"] = int(stream.get("sample_rate"))
            except (TypeError, ValueError):
                pass
        if data.get("channels") is None and isinstance(stream.get("channels"), int):
            data["channels"] = stream["channels"]
        if data.get("bit_depth") is None and isinstance(stream.get("bits_per_sample"), int):
            data["bit_depth"] = stream["bits_per_sample"]
        if stream.get("codec_name"):
            data["codec"] = str(stream["codec_name"])
    duration = None
    if isinstance(fmt.get("duration"), (str, int, float)):
        try:
            duration = float(fmt["duration"])
        except (TypeError, ValueError):
            duration = None
    if duration is None and isinstance(stream, dict) and stream.get("duration") is not None:
        try:
            duration = float(stream["duration"])
        except (TypeError, ValueError):
            duration = None
    if duration is not None and data.get("duration_seconds") is None:
        data["duration_seconds"] = round(duration, 6)
    data["ffprobe"] = True
    return data


def _inspect_wav(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            riff = handle.read(12)
            if len(riff) < 12 or riff[:4] != b"RIFF" or riff[8:12] != b"WAVE":
                raise ToolError("invalid WAV RIFF header", "INVALID_ASSET")
            channels = sample_rate = bit_depth = byte_rate = None
            data_bytes = 0
            fmt_audio_format = None
            while True:
                header = handle.read(8)
                if len(header) < 8:
                    break
                chunk_id, chunk_size = struct.unpack("<4sI", header)
                if chunk_id == b"fmt ":
                    payload = handle.read(min(chunk_size, 64))
                    if len(payload) >= 16:
                        (
                            fmt_audio_format,
                            channels,
                            sample_rate,
                            byte_rate,
                            _block_align,
                            bit_depth,
                        ) = struct.unpack("<HHIIHH", payload[:16])
                    if chunk_size > len(payload):
                        handle.seek(chunk_size - len(payload), os.SEEK_CUR)
                elif chunk_id == b"data":
                    data_bytes = int(chunk_size)
                    handle.seek(chunk_size, os.SEEK_CUR)
                else:
                    handle.seek(chunk_size, os.SEEK_CUR)
                if chunk_size % 2:
                    handle.seek(1, os.SEEK_CUR)
    except OSError as exc:
        raise ToolError(f"cannot read WAV file: {exc}", "READ_FAILED") from exc

    duration = None
    if data_bytes and byte_rate:
        duration = round(data_bytes / float(byte_rate), 6)
    elif data_bytes and sample_rate and channels and bit_depth:
        duration = round(data_bytes / (sample_rate * channels * max(1, bit_depth // 8)), 6)
    data: dict[str, Any] = {
        "format": "wav",
        "audio_format": fmt_audio_format,
        "channels": channels,
        "sample_rate": sample_rate,
        "bit_depth": bit_depth,
        "byte_rate": byte_rate,
        "data_bytes": data_bytes,
        "duration_seconds": duration,
        "ffprobe": False,
    }
    return _merge_ffprobe_audio(path, data)


_PNG_COLOR_TYPES = {
    0: "grayscale",
    2: "rgb",
    3: "palette",
    4: "grayscale_alpha",
    6: "rgba",
}


def _inspect_png(head: bytes) -> dict[str, Any]:
    signature = b"\x89PNG\r\n\x1a\n"
    if len(head) < 33 or head[:8] != signature:
        raise ToolError("invalid PNG header", "INVALID_ASSET")
    length, chunk_type = struct.unpack(">I4s", head[8:16])
    if chunk_type != b"IHDR" or length < 13:
        raise ToolError("PNG does not start with a valid IHDR chunk", "INVALID_ASSET")
    width, height, bit_depth, color_type = struct.unpack(">IIBB", head[16:26])
    return {
        "format": "png",
        "width": width,
        "height": height,
        "bit_depth": bit_depth,
        "color_type": color_type,
        "color_type_name": _PNG_COLOR_TYPES.get(color_type, "unknown"),
    }


_JPEG_SOF_MARKERS = frozenset(
    {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0x9C, 0x9D, 0x9E, 0x9F}
)


def _inspect_jpeg(path: Path) -> dict[str, Any]:
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if handle.read(2) != b"\xff\xd8":
                raise ToolError("invalid JPEG start marker", "INVALID_ASSET")
            guarded = 0
            while handle.tell() < size and guarded < 4096:
                guarded += 1
                byte = handle.read(1)
                if not byte:
                    break
                if byte != b"\xff":
                    continue
                marker_byte = handle.read(1)
                while marker_byte == b"\xff":
                    marker_byte = handle.read(1)
                if not marker_byte:
                    break
                marker = marker_byte[0]
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    continue
                length_bytes = handle.read(2)
                if len(length_bytes) < 2:
                    break
                segment_length = struct.unpack(">H", length_bytes)[0]
                if segment_length < 2:
                    raise ToolError("invalid JPEG segment length", "INVALID_ASSET")
                if marker in _JPEG_SOF_MARKERS:
                    payload = handle.read(6)
                    if len(payload) < 6:
                        break
                    precision, height, width, channels = struct.unpack(">BHHB", payload)
                    return {
                        "format": "jpeg",
                        "width": width,
                        "height": height,
                        "precision": precision,
                        "channels": channels,
                    }
                handle.seek(segment_length - 2, os.SEEK_CUR)
    except OSError as exc:
        raise ToolError(f"cannot read JPEG file: {exc}", "READ_FAILED") from exc
    raise ToolError("JPEG SOF marker was not found", "INVALID_ASSET")


def _inspect_webp(path: Path) -> dict[str, Any]:
    try:
        head = _file_head(path, 64)
    except ToolError:
        raise
    if len(head) < 16 or head[:4] != b"RIFF" or head[8:12] != b"WEBP":
        raise ToolError("invalid WEBP RIFF header", "INVALID_ASSET")
    variant = head[12:16]
    if variant == b"VP8X":
        if len(head) < 30:
            raise ToolError("truncated WEBP VP8X header", "INVALID_ASSET")
        width = 1 + int.from_bytes(head[24:27], "little")
        height = 1 + int.from_bytes(head[27:30], "little")
        return {"format": "webp", "variant": "VP8X", "width": width, "height": height}
    if variant == b"VP8 ":
        if len(head) < 30 or head[23:26] != b"\x9d\x01\x2a":
            raise ToolError("invalid WEBP VP8 header", "INVALID_ASSET")
        width = struct.unpack("<H", head[26:28])[0] & 0x3FFF
        height = struct.unpack("<H", head[28:30])[0] & 0x3FFF
        return {"format": "webp", "variant": "VP8", "width": width, "height": height}
    if variant == b"VP8L":
        if len(head) < 25 or head[20] != 0x2F:
            raise ToolError("invalid WEBP VP8L header", "INVALID_ASSET")
        bits = int.from_bytes(head[21:25], "little")
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
        return {"format": "webp", "variant": "VP8L", "width": width, "height": height}
    raise ToolError(f"unsupported WEBP chunk {variant!r}", "INVALID_ASSET")


@tool("read")
def inspect_asset_metadata(file_path: str) -> dict[str, Any]:
    """Inspect GLB/glTF, OBJ, WAV, PNG, JPEG or WEBP headers without raw dumps."""
    target = resolve_workspace_path(file_path, must_exist=True, allow_root=False)
    if not target.is_file():
        raise ToolError(f"not a file: {relative_to_workspace(target)}", "NOT_A_FILE")
    head = _file_head(target, 64)
    suffix = target.suffix.lower()

    data: dict[str, Any]
    if head[:4] == b"glTF" or suffix == ".glb":
        data = _inspect_glb(target)
    elif head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        data = _inspect_wav(target)
    elif (head[:4] == b"RIFF" and head[8:12] == b"WEBP") or suffix == ".webp":
        data = _inspect_webp(target)
    elif head[:8] == b"\x89PNG\r\n\x1a\n" or suffix == ".png":
        data = _inspect_png(head)
    elif head[:2] == b"\xff\xd8" or suffix in {".jpg", ".jpeg"}:
        data = _inspect_jpeg(target)
    elif suffix == ".gltf":
        data = _inspect_gltf(target)
    elif suffix == ".obj":
        data = _inspect_obj(target)
    else:
        raise ToolError(
            f"unsupported asset type: {suffix or '(none)'}", "UNSUPPORTED_ASSET"
        )
    data["path"] = relative_to_workspace(target)
    data["bytes"] = target.stat().st_size
    return ok(data)


__all__ = ["inspect_asset_metadata", "serial_and_usb_devices"]
