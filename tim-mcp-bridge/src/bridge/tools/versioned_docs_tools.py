"""Version-pinned library documentation resolution and caching tools.

Lockfiles and manifests inside a workspace are inspected first so answers are
tied to the exact dependency version used by that project. Fetched public
documentation is cached under ``.mcp_state/docs_cache/``.
"""

from __future__ import annotations

import hashlib
import html
import importlib.metadata
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from ._common import (
    ToolError,
    ok,
    relative_to_workspace,
    resolve_workspace_path,
    tool,
)

try:  # pragma: no cover - Python 3.11+
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

_MAX_MANIFEST_BYTES = 2_000_000
_MAX_DOC_BYTES = 2_000_000
_MAX_CACHE_CHARS = 500_000
_DOC_TIMEOUT = 15.0
_USER_AGENT = "tim-mcp-bridge/1.0 (+local docs cache)"
_EXACT_VERSION_RE = re.compile(r"^\d+(?:\.\d+)+(?:[-+][0-9A-Za-z._-]+)?$")
_SPEC_EXACT_RE = re.compile(r"^\s*(?:===?|~=)\s*([A-Za-z0-9][A-Za-z0-9._!+-]*)")


def _name_key(value: str) -> str:
    return re.sub(r"[-_.]+", "-", (value or "").strip().lower())


def _names_match(left: str, right: str) -> bool:
    return _name_key(left) == _name_key(right)


def _validate_library(value: Any) -> str:
    if not isinstance(value, str):
        raise ToolError("library_name must be a string", "INVALID_ARGUMENT")
    text = value.strip()
    if not text or "\x00" in text or len(text) > 200:
        raise ToolError("library_name must be 1..200 characters", "INVALID_ARGUMENT")
    if any(ch in text for ch in (" ", "\n", "\r", "\t")):
        raise ToolError("library_name has invalid whitespace", "INVALID_ARGUMENT")
    return text


def _validate_topic(value: Any) -> str:
    if not isinstance(value, str):
        raise ToolError("topic must be a string", "INVALID_ARGUMENT")
    text = value.strip()
    if not text or "\x00" in text or len(text) > 300:
        raise ToolError("topic must be 1..300 characters", "INVALID_ARGUMENT")
    return text


def _read_manifest(path: Path, root: Path) -> str | None:
    try:
        resolved = path.resolve()
    except OSError:
        return None
    if not resolved.is_relative_to(root) or not resolved.is_file():
        return None
    try:
        if resolved.stat().st_size > _MAX_MANIFEST_BYTES:
            return None
        return resolved.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _load_toml(path: Path, root: Path) -> dict[str, Any] | None:
    if tomllib is None:
        return None
    raw = _read_manifest(path, root)
    if raw is None:
        return None
    try:
        data = tomllib.loads(raw)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _load_json(path: Path, root: Path) -> dict[str, Any] | None:
    raw = _read_manifest(path, root)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _parse_spec_exact(spec: str) -> tuple[str | None, bool]:
    text = (spec or "").strip()
    if not text:
        return None, False
    match = _SPEC_EXACT_RE.match(text)
    if match is None:
        return None, False
    candidate = match.group(1).strip()
    if _EXACT_VERSION_RE.match(candidate) or re.match(r"^\d+(?:\.\d+)*$", candidate):
        # ``==`` is an exact pin; ``~=`` is a compatible release, not exact.
        if text.lstrip().startswith("=="):
            return candidate, True
        return None, False
    return None, False


def _add_evidence(
    evidence: list[dict[str, Any]],
    *,
    file: str,
    ecosystem: str,
    spec: str,
    version: str | None,
    pinned: bool,
    priority: int,
    manifest: str,
) -> None:
    if len(evidence) >= 100:
        return
    evidence.append(
        {
            "file": file,
            "manifest": manifest,
            "ecosystem": ecosystem,
            "spec": spec,
            "version": version,
            "pinned": bool(pinned),
            "priority": priority,
        }
    )


def _record_python_spec(
    evidence: list[dict[str, Any]],
    library: str,
    spec: str,
    *,
    file: str,
    manifest: str,
    priority: int,
) -> None:
    text = spec.strip()
    if not text or text.startswith("-"):
        return
    text = text.split(";", 1)[0].strip()
    match = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?\s*(.*)$", text)
    if match is None or not _names_match(match.group(1), library):
        return
    raw_spec = match.group(2).strip()
    version, pinned = _parse_spec_exact(raw_spec)
    _add_evidence(
        evidence,
        file=file,
        ecosystem="python",
        spec=raw_spec or "*",
        version=version,
        pinned=pinned,
        priority=priority if version else 10,
        manifest=manifest,
    )


def _record_npm_spec(
    evidence: list[dict[str, Any]],
    library: str,
    name: str,
    spec: str,
    *,
    file: str,
    manifest: str,
    priority: int,
) -> None:
    if not _names_match(name, library):
        return
    text = str(spec).strip()
    pinned = bool(_EXACT_VERSION_RE.match(text))
    version = text if pinned else None
    _add_evidence(
        evidence,
        file=file,
        ecosystem="npm",
        spec=text or "*",
        version=version,
        pinned=pinned,
        priority=priority if version else 10,
        manifest=manifest,
    )


def _record_cargo_spec(
    evidence: list[dict[str, Any]],
    library: str,
    name: str,
    spec: Any,
    *,
    file: str,
    manifest: str,
    priority: int,
) -> None:
    if not _names_match(name, library):
        return
    if isinstance(spec, dict):
        text = str(spec.get("version") or "*").strip()
    else:
        text = str(spec or "*").strip()
    # Cargo uses a leading ``=`` for an exact version requirement.
    exact = text.startswith("=") and not text.startswith("==")
    version_text = text.lstrip("=").strip() if exact else text
    pinned = exact and bool(_EXACT_VERSION_RE.match(version_text))
    _add_evidence(
        evidence,
        file=file,
        ecosystem="cargo",
        spec=text,
        version=version_text if pinned else None,
        pinned=pinned,
        priority=priority if pinned else 10,
        manifest=manifest,
    )


def _collect_python_lock_evidence(
    evidence: list[dict[str, Any]], workspace: Path, library: str
) -> None:
    pyproject = workspace / "pyproject.toml"
    data = _load_toml(pyproject, workspace)
    if data:
        project = data.get("project")
        if isinstance(project, dict):
            deps = project.get("dependencies")
            if isinstance(deps, list):
                for dep in deps:
                    if isinstance(dep, str):
                        _record_python_spec(
                            evidence,
                            library,
                            dep,
                            file="pyproject.toml",
                            manifest="project.dependencies",
                            priority=2,
                        )
            optional = project.get("optional-dependencies")
            if isinstance(optional, dict):
                for group, deps in optional.items():
                    if isinstance(deps, list):
                        for dep in deps:
                            if isinstance(dep, str):
                                _record_python_spec(
                                    evidence,
                                    library,
                                    dep,
                                    file="pyproject.toml",
                                    manifest=f"project.optional-dependencies.{group}",
                                    priority=2,
                                )
        poetry = data.get("tool", {})
        if isinstance(poetry, dict):
            poetry = poetry.get("poetry", {})
        if isinstance(poetry, dict):
            deps = poetry.get("dependencies")
            if isinstance(deps, dict):
                for name, spec in deps.items():
                    if name.lower() == "python" or not _names_match(str(name), library):
                        continue
                    text = spec if isinstance(spec, str) else str(spec.get("version", "*")) if isinstance(spec, dict) else "*"
                    version, pinned = _parse_spec_exact(text)
                    _add_evidence(
                        evidence,
                        file="pyproject.toml",
                        ecosystem="python",
                        manifest="tool.poetry.dependencies",
                        spec=text,
                        version=version,
                        pinned=pinned,
                        priority=2 if pinned else 10,
                    )
            groups = poetry.get("group")
            if isinstance(groups, dict):
                for group_name, group in groups.items():
                    if not isinstance(group, dict):
                        continue
                    deps = group.get("dependencies")
                    if isinstance(deps, dict):
                        for name, spec in deps.items():
                            if not _names_match(str(name), library):
                                continue
                            text = spec if isinstance(spec, str) else str(spec.get("version", "*")) if isinstance(spec, dict) else "*"
                            version, pinned = _parse_spec_exact(text)
                            _add_evidence(
                                evidence,
                                file="pyproject.toml",
                                ecosystem="python",
                                manifest=f"tool.poetry.group.{group_name}.dependencies",
                                spec=text,
                                version=version,
                                pinned=pinned,
                                priority=2 if pinned else 10,
                            )

    try:
        requirement_files = sorted(workspace.glob("requirements*.txt"))
    except OSError:
        requirement_files = []
    for req_path in requirement_files[:20]:
        raw = _read_manifest(req_path, workspace)
        if raw is None:
            continue
        for line in raw.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith("-"):
                continue
            stripped = re.split(r"\s+#", stripped, maxsplit=1)[0].strip()
            _record_python_spec(
                evidence,
                library,
                stripped,
                file=req_path.name,
                manifest=req_path.name,
                priority=2,
            )

    uv_lock = workspace / "uv.lock"
    uv_data = _load_toml(uv_lock, workspace)
    if uv_data:
        packages = uv_data.get("package")
        if isinstance(packages, list):
            for package in packages:
                if not isinstance(package, dict):
                    continue
                name = str(package.get("name") or "")
                version = str(package.get("version") or "")
                if _names_match(name, library) and version:
                    _add_evidence(
                        evidence,
                        file="uv.lock",
                        ecosystem="python",
                        manifest="package",
                        spec=f"=={version}",
                        version=version,
                        pinned=True,
                        priority=1,
                    )


def _collect_npm_evidence(
    evidence: list[dict[str, Any]], workspace: Path, library: str
) -> None:
    package_json = workspace / "package.json"
    data = _load_json(package_json, workspace)
    if data:
        for section in (
            "dependencies",
            "devDependencies",
            "peerDependencies",
            "optionalDependencies",
        ):
            deps = data.get(section)
            if not isinstance(deps, dict):
                continue
            for name, spec in deps.items():
                if isinstance(spec, str):
                    _record_npm_spec(
                        evidence,
                        library,
                        str(name),
                        spec,
                        file="package.json",
                        manifest=section,
                        priority=2,
                    )

    lock = workspace / "package-lock.json"
    lock_data = _load_json(lock, workspace)
    if lock_data:
        packages = lock_data.get("packages")
        if isinstance(packages, dict):
            suffix = f"node_modules/{library}"
            for key, entry in packages.items():
                if not isinstance(entry, dict):
                    continue
                key_text = str(key)
                if key_text == suffix or key_text.endswith("/" + suffix):
                    version = str(entry.get("version") or "")
                    if version:
                        _add_evidence(
                            evidence,
                            file="package-lock.json",
                            ecosystem="npm",
                            manifest=key_text,
                            spec=version,
                            version=version,
                            pinned=True,
                            priority=1,
                        )
        dependencies = lock_data.get("dependencies")
        if isinstance(dependencies, dict):
            for name, entry in dependencies.items():
                if isinstance(entry, dict) and _names_match(str(name), library):
                    version = str(entry.get("version") or "")
                    if version:
                        _add_evidence(
                            evidence,
                            file="package-lock.json",
                            ecosystem="npm",
                            manifest=f"dependencies.{name}",
                            spec=version,
                            version=version,
                            pinned=True,
                            priority=1,
                        )


def _collect_cargo_evidence(
    evidence: list[dict[str, Any]], workspace: Path, library: str
) -> None:
    cargo_toml = workspace / "Cargo.toml"
    data = _load_toml(cargo_toml, workspace)
    if data:
        for section in (
            "dependencies",
            "dev-dependencies",
            "build-dependencies",
        ):
            deps = data.get(section)
            if isinstance(deps, dict):
                for name, spec in deps.items():
                    _record_cargo_spec(
                        evidence,
                        library,
                        str(name),
                        spec,
                        file="Cargo.toml",
                        manifest=section,
                        priority=2,
                    )
        workspace_deps = data.get("workspace")
        if isinstance(workspace_deps, dict):
            deps = workspace_deps.get("dependencies")
            if isinstance(deps, dict):
                for name, spec in deps.items():
                    _record_cargo_spec(
                        evidence,
                        library,
                        str(name),
                        spec,
                        file="Cargo.toml",
                        manifest="workspace.dependencies",
                        priority=2,
                    )

    cargo_lock = workspace / "Cargo.lock"
    lock_data = _load_toml(cargo_lock, workspace)
    if lock_data:
        packages = lock_data.get("package")
        if isinstance(packages, list):
            for package in packages:
                if not isinstance(package, dict):
                    continue
                name = str(package.get("name") or "")
                version = str(package.get("version") or "")
                if _names_match(name, library) and version:
                    _add_evidence(
                        evidence,
                        file="Cargo.lock",
                        ecosystem="cargo",
                        manifest="package",
                        spec=version,
                        version=version,
                        pinned=True,
                        priority=1,
                    )


def _installed_version(library: str) -> str | None:
    candidates = [library]
    variants = {library, library.replace("-", "_"), library.replace("_", "-")}
    candidates.extend(sorted(variants))
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        try:
            version = importlib.metadata.version(candidate)
        except (importlib.metadata.PackageNotFoundError, ValueError):
            continue
        if version:
            return str(version)
    return None


def _doc_urls(ecosystem: str, library: str, version: str) -> tuple[str, list[str]]:
    quoted = urllib.parse.quote(library, safe="@")
    quoted_path = urllib.parse.quote(library, safe="")
    quoted_version = urllib.parse.quote(version, safe="")
    if ecosystem == "npm":
        source = f"https://www.npmjs.com/package/{quoted}/v/{quoted_version}"
        api = f"https://registry.npmjs.org/{urllib.parse.quote(library, safe='@')}/{quoted_version}"
        return source, [api, source]
    if ecosystem == "cargo":
        source = f"https://docs.rs/{quoted_path}/{quoted_version}/{quoted_path}/"
        api = f"https://crates.io/api/v1/crates/{quoted_path}/{quoted_version}/readme"
        return source, [api, source]
    source = f"https://pypi.org/project/{quoted_path}/{quoted_version}/"
    api = f"https://pypi.org/pypi/{quoted_path}/{quoted_version}/json"
    return source, [api, source]


def _resolve_library_impl(library_name: str, workspace_path: str = ".") -> dict[str, Any]:
    library = _validate_library(library_name)
    if not isinstance(workspace_path, str):
        raise ToolError("workspace_path must be a string", "INVALID_ARGUMENT")
    workspace = resolve_workspace_path(workspace_path, must_exist=True)
    if not workspace.is_dir():
        raise ToolError("workspace_path must be a directory", "INVALID_ARGUMENT")

    evidence: list[dict[str, Any]] = []
    _collect_python_lock_evidence(evidence, workspace, library)
    _collect_npm_evidence(evidence, workspace, library)
    _collect_cargo_evidence(evidence, workspace, library)

    installed = _installed_version(library)
    if installed:
        _add_evidence(
            evidence,
            file="<installed>",
            ecosystem="python",
            manifest="importlib.metadata",
            spec=f"=={installed}",
            version=installed,
            pinned=True,
            priority=4,
        )

    pinned = [entry for entry in evidence if entry["version"] and entry["pinned"]]
    pinned.sort(key=lambda entry: (int(entry["priority"]), entry["file"], entry["manifest"]))
    ecosystem = "python"
    version: str | None = None
    if pinned:
        chosen = pinned[0]
        version = str(chosen["version"])
        ecosystem = str(chosen["ecosystem"])
    else:
        # No exact pin: infer ecosystem from the strongest manifest evidence.
        constraints = [entry for entry in evidence if entry.get("ecosystem")]
        if constraints:
            constraints.sort(key=lambda entry: (int(entry["priority"]), entry["file"]))
            ecosystem = str(constraints[0]["ecosystem"])

    source_url: str | None = None
    urls: list[str] = []
    if version:
        source_url, urls = _doc_urls(ecosystem, library, version)
    constraints_list = [
        {
            "file": entry["file"],
            "manifest": entry["manifest"],
            "spec": entry["spec"],
        }
        for entry in evidence
        if not entry["pinned"]
    ]
    public_evidence = [
        {key: value for key, value in entry.items() if key != "priority"}
        for entry in evidence
    ]
    return {
        "library": library,
        "name": library,
        "normalized_name": _name_key(library),
        "resolved": bool(version),
        "version": version,
        "ecosystem": ecosystem,
        "source_url": source_url,
        "doc_urls": urls,
        "constraints": constraints_list,
        "evidence": public_evidence,
        "workspace_path": relative_to_workspace(workspace),
    }


@tool("read")
def docs_resolve_library(library_name: str, workspace_path: str = ".") -> dict[str, Any]:
    """Resolve a library's pinned version and documentation URL from workspace manifests."""
    return ok(_resolve_library_impl(library_name, workspace_path))


def _is_public_ip(address: Any) -> bool:
    if (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or not address.is_global
    ):
        return False
    if str(address) == "169.254.169.254":
        return False
    return True


def _validate_public_doc_url(url: str) -> str:
    if not isinstance(url, str) or not url.strip() or "\x00" in url:
        raise ToolError("invalid documentation URL", "INVALID_URL")
    text = url.strip()
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in {"http", "https"}:
        raise ToolError("documentation URL must use http or https", "INVALID_URL")
    if parsed.username is not None or parsed.password is not None:
        raise ToolError("credentials in documentation URL are not allowed", "INVALID_URL")
    if not parsed.hostname:
        raise ToolError("documentation URL has no host", "INVALID_URL")
    host = parsed.hostname.lower().strip("[]")
    if host in {"localhost", "metadata.google.internal"}:
        raise ToolError("SSRF refusal: local documentation URL is not allowed", "SSRF_REFUSED")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ToolError(f"cannot resolve documentation host {host!r}", "FETCH_FAILED") from exc
    if not infos:
        raise ToolError(f"documentation host {host!r} did not resolve", "FETCH_FAILED")
    import ipaddress

    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]
        try:
            address = ipaddress.ip_address(raw)
        except ValueError as exc:
            raise ToolError("invalid resolved documentation address", "SSRF_REFUSED") from exc
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if not _is_public_ip(address):
            raise ToolError(
                f"SSRF refusal: documentation host {host!r} resolves to a non-public address",
                "SSRF_REFUSED",
            )
    return text


class _ValidatedRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = 3

    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Any:
        target = urllib.parse.urljoin(req.full_url, newurl)
        _validate_public_doc_url(target)
        return super().redirect_request(req, fp, code, msg, headers, target)


def _fetch_public_text(
    url: str,
    *,
    timeout: float = _DOC_TIMEOUT,
    max_bytes: int = _MAX_DOC_BYTES,
) -> str:
    safe_url = _validate_public_doc_url(url)
    request = urllib.request.Request(
        safe_url,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/json, text/plain, text/html, */*"},
    )
    opener = urllib.request.build_opener(_ValidatedRedirectHandler())
    try:
        with opener.open(request, timeout=timeout) as response:
            data = response.read(max_bytes + 1)
    except ToolError:
        raise
    except urllib.error.HTTPError as exc:
        raise ToolError(f"documentation fetch failed: HTTP {exc.code}", "FETCH_FAILED") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ToolError(f"documentation fetch failed: {exc}", "FETCH_FAILED") from exc
    if len(data) > max_bytes:
        data = data[:max_bytes]
    return data.decode("utf-8", "replace")


class _HtmlToText(HTMLParser):
    _SKIP = frozenset({"script", "style", "noscript", "svg", "template"})
    _BLOCK = frozenset(
        {
            "p",
            "div",
            "section",
            "article",
            "header",
            "footer",
            "li",
            "tr",
            "pre",
            "blockquote",
            "br",
            "hr",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        if lowered in self._SKIP:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if lowered in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            level = int(lowered[1])
            self.parts.append("\n\n" + "#" * level + " ")
        elif lowered == "li":
            self.parts.append("\n- ")
        elif lowered in self._BLOCK:
            self.parts.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered in self._SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if lowered in {"h1", "h2", "h3", "h4", "h5", "h6"} or lowered in self._BLOCK:
            self.parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth and data:
            self.parts.append(data)

    def text(self) -> str:
        return "".join(self.parts)


def _html_to_markdown(raw: str) -> str:
    if "<" not in raw or ">" not in raw:
        cleaned = raw.strip()
    else:
        parser = _HtmlToText()
        try:
            parser.feed(raw)
            parser.close()
            cleaned = parser.text()
        except Exception:
            cleaned = re.sub(r"<[^>]+>", " ", raw)
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _extract_document(raw: str, url: str, ecosystem: str) -> str:
    if url.endswith("/json") or "registry.npmjs.org" in url or "crates.io/api/v1/crates" in url:
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            payload = None
        if isinstance(payload, dict):
            candidates: list[Any] = []
            info = payload.get("info")
            if isinstance(info, dict):
                candidates.extend([info.get("description"), info.get("summary")])
            candidates.extend(
                [
                    payload.get("readme"),
                    payload.get("description"),
                    payload.get("content"),
                ]
            )
            for candidate in candidates:
                if isinstance(candidate, str) and candidate.strip():
                    text = candidate.strip()
                    if "<" in text and ">" in text:
                        text = _html_to_markdown(text)
                    return text[:_MAX_CACHE_CHARS]
    if "html" in raw[:2000].lower() or raw.lstrip().startswith("<"):
        text = _html_to_markdown(raw)
    else:
        text = raw.strip()
    return text[:_MAX_CACHE_CHARS]


def _excerpt(text: str, topic: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    lowered = text.lower()
    needle = topic.strip().lower()
    match_index = lowered.find(needle)
    if match_index < 0:
        # Try individual meaningful keywords when the full phrase is absent.
        tokens = [token for token in re.findall(r"[a-z0-9_]+", needle) if len(token) >= 3]
        for token in tokens:
            match_index = lowered.find(token)
            if match_index >= 0:
                break
    if match_index < 0:
        return text[:max_chars], True
    line_start = text.rfind("\n", 0, match_index)
    start = max(0, line_start + 1 if line_start >= 0 else match_index)
    end = min(len(text), start + max_chars)
    if end - start < max_chars and len(text) > max_chars:
        start = max(0, end - max_chars)
    return text[start:end], True


def _cache_file(library: str, version: str, topic: str) -> Path:
    cache_dir = resolve_workspace_path(".mcp_state/docs_cache", must_exist=False)
    cache_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(
        f"{_name_key(library)}|{version}|{topic.strip().lower()}".encode("utf-8")
    ).hexdigest()[:24]
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", _name_key(library)).strip("-.")[:60] or "docs"
    filename = f"{safe}-{digest}.json"
    target = resolve_workspace_path(f".mcp_state/docs_cache/{filename}", must_exist=False)
    return target


def _read_cache(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("content"), str):
        return None
    return data


def _write_cache(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


@tool("read")
def docs_fetch_versioned(
    library_name: str,
    topic: str,
    version: str = "auto",
    cache_only: bool = False,
    max_chars: int = 20000,
) -> dict[str, Any]:
    """Fetch and cache version-pinned library documentation excerpts."""
    library = _validate_library(library_name)
    clean_topic = _validate_topic(topic)
    if isinstance(max_chars, bool):
        raise ToolError("max_chars must be an integer", "INVALID_ARGUMENT")
    try:
        cap = int(max_chars)
    except (TypeError, ValueError) as exc:
        raise ToolError("max_chars must be an integer", "INVALID_ARGUMENT") from exc
    cap = max(500, min(cap, 100_000))
    if not isinstance(version, str):
        raise ToolError("version must be a string", "INVALID_ARGUMENT")
    requested_version = version.strip() or "auto"
    if len(requested_version) > 120 or "\x00" in requested_version:
        raise ToolError("version is invalid or too long", "INVALID_ARGUMENT")

    info: dict[str, Any] | None = None
    if requested_version.lower() == "auto":
        info = _resolve_library_impl(library)
        resolved_version = info.get("version")
        if not resolved_version:
            raise ToolError(
                f"cannot resolve a pinned version for {library!r} in this workspace",
                "UNRESOLVED_VERSION",
            )
        version_value = str(resolved_version)
    else:
        version_value = requested_version
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._!+@/-]{0,119}$", version_value):
            raise ToolError("version contains invalid characters", "INVALID_ARGUMENT")
        info = _resolve_library_impl(library)
        if info.get("ecosystem") not in {"python", "npm", "cargo"}:
            info["ecosystem"] = "python"

    ecosystem = str(info.get("ecosystem") or "python") if info else "python"
    if ecosystem not in {"python", "npm", "cargo"}:
        ecosystem = "python"
    cache_path = _cache_file(library, version_value, clean_topic)
    cached_payload = _read_cache(cache_path)
    if cached_payload is not None:
        content = str(cached_payload.get("content") or "")
        excerpt, truncated = _excerpt(content, clean_topic, cap)
        return ok(
            {
                "library": library,
                "version": version_value,
                "topic": clean_topic,
                "found": True,
                "cached": True,
                "source_url": cached_payload.get("source_url"),
                "content": excerpt,
                "char_count": len(excerpt),
                "total_chars": len(content),
                "truncated": truncated,
                "cache_path": relative_to_workspace(cache_path),
            },
            truncated=truncated,
        )

    if cache_only:
        return ok(
            {
                "library": library,
                "version": version_value,
                "topic": clean_topic,
                "found": False,
                "cached": False,
                "cache_path": relative_to_workspace(cache_path),
                "reason": "documentation is not present in the local cache",
            }
        )

    source_url, urls = _doc_urls(ecosystem, library, version_value)
    errors: list[str] = []
    content = ""
    fetched_url = source_url
    for url in urls:
        try:
            raw = _fetch_public_text(url)
        except ToolError as exc:
            errors.append(f"{url}: {exc.message}")
            continue
        extracted = _extract_document(raw, url, ecosystem)
        if extracted:
            content = extracted
            fetched_url = url
            break
        errors.append(f"{url}: empty response")

    if not content:
        detail = "; ".join(errors)[:800] if errors else "no documentation source returned content"
        raise ToolError(f"could not fetch documentation for {library} {version_value}: {detail}", "FETCH_FAILED")

    payload = {
        "library": library,
        "version": version_value,
        "topic": clean_topic,
        "content": content[:_MAX_CACHE_CHARS],
        "source_url": fetched_url,
        "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    try:
        _write_cache(cache_path, payload)
    except OSError:
        pass
    excerpt, truncated = _excerpt(payload["content"], clean_topic, cap)
    return ok(
        {
            "library": library,
            "version": version_value,
            "topic": clean_topic,
            "found": True,
            "cached": False,
            "source_url": fetched_url,
            "content": excerpt,
            "char_count": len(excerpt),
            "total_chars": len(payload["content"]),
            "truncated": truncated,
            "cache_path": relative_to_workspace(cache_path),
        },
        truncated=truncated,
    )
