"""Regression tests for the agentic coding tool modules."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bridge.tools import (  # noqa: E402
    build_test_tools,
    code_intel,
    context_tools,
    file_edit_tools,
    git_tools,
    runtime_tools,
)

GIT = shutil.which("git")


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    app = ws / "app"
    (app / "tests").mkdir(parents=True)
    (app / "main.py").write_text(
        "class Greeter:\n"
        "    def greet(self, name: str) -> str:\n"
        "        return f'hi {name}'\n\n"
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n",
        encoding="utf-8",
    )
    (app / "tests" / "test_ok.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    (app / "notes.txt").write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("outside\n", encoding="utf-8")
    return ws


@pytest.fixture()
def unlocked(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BRIDGE_WORKSPACE", str(root))
    monkeypatch.setenv("BRIDGE_READ_ONLY", "false")
    monkeypatch.setenv("BRIDGE_KILL_SWITCH", "false")
    monkeypatch.setenv("BRIDGE_DATA_DIR", str(root / "data"))
    monkeypatch.delenv("BRIDGE_WRITE_ALLOW", raising=False)
    return root


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    if not GIT:
        pytest.skip("git is not installed")
    merged_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    if env:
        merged_env.update(env)
    result = subprocess.run(
        [GIT, *args], cwd=repo, env=merged_env, capture_output=True, text=True, check=True
    )
    return result.stdout


@pytest.fixture()
def repo(unlocked: Path) -> Path:
    repo_dir = unlocked / "repo"
    repo_dir.mkdir()
    (repo_dir / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo_dir, "init", "-q")
    _git(repo_dir, "add", "a.txt")
    _git(repo_dir, "commit", "-qm", "init")
    return repo_dir


# -- file edit tools ---------------------------------------------------------


def test_read_file_lines_window_and_bounds(unlocked: Path):
    result = file_edit_tools.read_file_lines("app/notes.txt", 2, 3)
    assert result["ok"] is True, result
    data = result["data"]
    assert data["start_line"] == 2 and data["end_line"] == 3
    assert data["total_lines"] == 4
    assert [item["text"] for item in data["lines"]] == ["two", "three"]
    assert "2 | two" in data["numbered"]
    assert file_edit_tools.read_file_lines("app/notes.txt", 0, 2)["ok"] is False
    assert file_edit_tools.read_file_lines("../outside.txt", 1, 1)["ok"] is False
    assert file_edit_tools.read_file_lines(".env", 1, 1)["ok"] is False


def test_replace_exact_block_requires_unique_match(unlocked: Path):
    result = file_edit_tools.replace_exact_block(
        "app/notes.txt", "two\nthree", "TWO\nTHREE", approve=True
    )
    assert result["ok"] is True, result
    assert result["data"]["changed"] is True
    assert "TWO" in result["data"]["diff"]
    text = (unlocked / "app" / "notes.txt").read_text(encoding="utf-8")
    assert text == "one\nTWO\nTHREE\nfour\n"

    missing = file_edit_tools.replace_exact_block("app/notes.txt", "nope", "x", approve=True)
    assert missing["ok"] is False
    mismatch = file_edit_tools.replace_exact_block(
        "app/notes.txt", "one\n", "x\n", expected_count=2, approve=True
    )
    assert mismatch["ok"] is False
    assert "expected 2" in (mismatch["error"] or "")
    assert file_edit_tools.replace_exact_block(
        "app/notes.txt", "one", "x", approve=False
    )["ok"] is False


def test_patch_line_range_atomic_and_bounds(unlocked: Path):
    result = file_edit_tools.patch_line_range(
        "app/notes.txt", 2, 3, "middle\n", approve=True
    )
    assert result["ok"] is True, result
    text = (unlocked / "app" / "notes.txt").read_text(encoding="utf-8")
    assert text == "one\nmiddle\nfour\n"
    assert file_edit_tools.patch_line_range(
        "app/notes.txt", 1, 99, "x\n", approve=True
    )["ok"] is False
    assert file_edit_tools.patch_line_range(
        "app/notes.txt", 1, 1, "x\n", approve=False
    )["ok"] is False


def test_apply_unified_diff_dry_run_and_apply(unlocked: Path):
    diff = (
        "--- a/app/notes.txt\n"
        "+++ b/app/notes.txt\n"
        "@@ -1,2 +1,2 @@\n"
        "-one\n"
        "-two\n"
        "+ONE\n"
        "+TWO\n"
    )
    dry = file_edit_tools.apply_unified_diff(diff, dry_run=True, approve=True)
    assert dry["ok"] is True, dry
    assert dry["data"]["changed"] is True
    assert (unlocked / "app" / "notes.txt").read_text(encoding="utf-8").startswith("one\n")

    applied = file_edit_tools.apply_unified_diff(diff, approve=True)
    assert applied["ok"] is True, applied
    assert applied["data"]["changed_count"] == 1
    assert (unlocked / "app" / "notes.txt").read_text(encoding="utf-8") == (
        "ONE\nTWO\nthree\nfour\n"
    )

    traversal = "--- a/../outside.txt\n+++ b/../outside.txt\n@@ -1 +1 @@\n-outside\n+owned\n"
    assert file_edit_tools.apply_unified_diff(traversal, approve=True)["ok"] is False
    assert file_edit_tools.apply_unified_diff(diff, approve=False)["ok"] is False


def test_apply_unified_diff_rolls_back_partial_failure(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    diff = (
        "--- a/app/notes.txt\n"
        "+++ b/app/notes.txt\n"
        "@@ -1 +1 @@\n"
        "-one\n"
        "+ONE\n"
        "--- a/app/main.py\n"
        "+++ b/app/main.py\n"
        "@@ -1 +1 @@\n"
        "-class Greeter:\n"
        "+class Greeter2:\n"
    )
    original_notes = (unlocked / "app" / "notes.txt").read_text(encoding="utf-8")
    original_main = (unlocked / "app" / "main.py").read_text(encoding="utf-8")
    real_write = file_edit_tools._atomic_write
    calls = {"count": 0}

    def flaky_write(target: Path, new_text: str, **kwargs: Any) -> None:
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("simulated disk full")
        real_write(target, new_text, **kwargs)

    monkeypatch.setattr(file_edit_tools, "_atomic_write", flaky_write)
    failed = file_edit_tools.apply_unified_diff(diff, approve=True)
    assert failed["ok"] is False
    assert (unlocked / "app" / "notes.txt").read_text(encoding="utf-8") == original_notes
    assert (unlocked / "app" / "main.py").read_text(encoding="utf-8") == original_main


def test_create_move_and_delete_file(unlocked: Path):
    created = file_edit_tools.create_or_overwrite_file(
        "app/new/deep.txt", "hello\n", approve=True
    )
    assert created["ok"] is True, created
    assert created["data"]["created"] is True
    assert (unlocked / "app" / "new" / "deep.txt").read_text(encoding="utf-8") == "hello\n"

    refuse = file_edit_tools.create_or_overwrite_file(
        "app/new/deep.txt", "other\n", overwrite=False, approve=True
    )
    assert refuse["ok"] is False
    missing_parent = file_edit_tools.create_or_overwrite_file(
        "app/nope/deep.txt", "x\n", create_dirs=False, approve=True
    )
    assert missing_parent["ok"] is False

    moved = file_edit_tools.move_or_delete_file(
        "app/new/deep.txt", "app/new/moved.txt", approve=True
    )
    assert moved["ok"] is True, moved
    assert (unlocked / "app" / "new" / "moved.txt").is_file()
    assert not (unlocked / "app" / "new" / "deep.txt").exists()

    refused_escape = file_edit_tools.move_or_delete_file(
        "app/new/moved.txt", "../outside.txt", approve=True
    )
    assert refused_escape["ok"] is False
    refused_dir = file_edit_tools.move_or_delete_file("app/new", approve=True)
    assert refused_dir["ok"] is False

    deleted = file_edit_tools.move_or_delete_file("app/new/moved.txt", approve=True)
    assert deleted["ok"] is True, deleted
    assert not (unlocked / "app" / "new" / "moved.txt").exists()


# -- code intelligence -------------------------------------------------------


def test_find_files_skips_protected_and_build_dirs(unlocked: Path):
    (unlocked / "app" / "node_modules").mkdir()
    (unlocked / "app" / "node_modules" / "lib.js").write_text("x\n", encoding="utf-8")
    (unlocked / ".secrets").mkdir()
    (unlocked / ".secrets" / "bridge-http.env").write_text("x\n", encoding="utf-8")
    result = code_intel.find_files("*.py")
    assert result["ok"] is True, result
    paths = {item["path"] if isinstance(item, dict) else item for item in result["data"]["files"]}
    assert "app/main.py" in paths
    assert not any(".secrets" in item or ".env" in item for item in paths)

    all_files = code_intel.find_files("*")
    assert all_files["ok"] is True
    all_paths = str(all_files["data"])
    assert "node_modules" not in all_paths
    assert ".secrets" not in all_paths


def test_ast_outline_rust_and_c(unlocked: Path):
    (unlocked / "app" / "lib.rs").write_text(
        "pub struct Point {\n    pub x: i32,\n}\n\n"
        "impl Point {\n    pub fn new(x: i32) -> Self { Point { x } }\n}\n\n"
        "pub fn add(a: i32, b: i32) -> i32 {\n    a + b\n}\n",
        encoding="utf-8",
    )
    (unlocked / "app" / "native.c").write_text(
        "struct Node {\n    int value;\n};\n\n"
        "int add(int a, int b) {\n    return a + b;\n}\n",
        encoding="utf-8",
    )
    rust = code_intel.ast_outline("app/lib.rs")
    assert rust["ok"] is True, rust
    rust_names = {item["name"] for item in rust["data"]["symbols"]}
    assert {"Point", "new", "add"} <= rust_names

    c_file = code_intel.ast_outline("app/native.c")
    assert c_file["ok"] is True, c_file
    c_names = {item["name"] for item in c_file["data"]["symbols"]}
    assert {"Node", "add"} <= c_names


def test_find_symbol_references_separates_definitions(unlocked: Path):
    result = code_intel.find_symbol_references("add")
    assert result["ok"] is True, result
    assert result["data"]["definition_count"] >= 1
    assert any(item["path"] == "app/main.py" for item in result["data"]["definitions"])
    assert code_intel.find_symbol_references("")["ok"] is False


def test_ripgrep_case_insensitive_fallback(unlocked: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(code_intel.shutil, "which", lambda name: None)
    sensitive = code_intel.ripgrep_search("HELLO", glob="*.txt")
    assert sensitive["ok"] is True and sensitive["data"]["count"] == 0
    insensitive = code_intel.ripgrep_search("HELLO", glob="*.txt", case_sensitive=False)
    assert insensitive["ok"] is True and insensitive["data"]["engine"] == "python"


def test_dependency_map_reads_manifests(unlocked: Path):
    app = unlocked / "app"
    (app / "pyproject.toml").write_text(
        "[project]\nname = 'demo'\ndependencies = ['requests>=2']\n"
        "[project.optional-dependencies]\ntest = ['pytest>=8']\n",
        encoding="utf-8",
    )
    (app / "requirements-dev.txt").write_text("ruff==0.1\n", encoding="utf-8")
    (app / "package.json").write_text(
        json.dumps(
            {
                "scripts": {"test": "vitest"},
                "dependencies": {"react": "^18"},
                "devDependencies": {"vitest": "^1"},
            }
        ),
        encoding="utf-8",
    )
    (app / "Cargo.toml").write_text(
        "[package]\nname = 'demo'\n[dependencies]\nserde = '1'\n", encoding="utf-8"
    )
    result = code_intel.dependency_map("app")
    assert result["ok"] is True, result
    data = result["data"]
    assert data["ecosystems"] == {"python": True, "node": True, "rust": True}
    deps = {item["name"] for item in data["dependencies"]}
    dev = {item["name"] for item in data["dev_dependencies"]}
    scripts = {item["name"] for item in data["scripts"]}
    assert {"requests", "react", "serde"} <= deps
    assert {"pytest", "ruff", "vitest"} <= dev
    assert "test" in scripts
    assert code_intel.dependency_map("missing")["ok"] is False


# -- git tools ---------------------------------------------------------------


def test_git_show_and_stash_restore(unlocked: Path, repo: Path):
    shown = git_tools.git_show("repo", "HEAD", max_lines=20)
    assert shown["ok"] is True, shown
    assert shown["data"]["subject"] == "init"
    assert len(shown["data"]["hash"]) == 40
    assert "+one" in shown["data"]["diff"]
    assert git_tools.git_show("repo", "--output=/tmp/x")["ok"] is False

    (repo / "a.txt").write_text("changed\n", encoding="utf-8")
    stashed = git_tools.git_stash_or_restore("repo", "stash", ["a.txt"], approve=True)
    assert stashed["ok"] is True, stashed
    assert (repo / "a.txt").read_text(encoding="utf-8") == "one\n"
    popped = git_tools.git_stash_or_restore("repo", "pop", approve=True)
    assert popped["ok"] is True, popped
    assert (repo / "a.txt").read_text(encoding="utf-8") == "changed\n"

    restored = git_tools.git_stash_or_restore("repo", "restore", ["a.txt"], approve=True)
    assert restored["ok"] is True, restored
    assert (repo / "a.txt").read_text(encoding="utf-8") == "one\n"

    assert git_tools.git_stash_or_restore("repo", "bogus", approve=True)["ok"] is False
    assert git_tools.git_stash_or_restore("repo", "restore", approve=True)["ok"] is False
    assert git_tools.git_stash_or_restore("repo", "stash", ["../outside.txt"], approve=True)[
        "ok"
    ] is False
    assert git_tools.git_stash_or_restore("repo", "stash", approve=False)["ok"] is False


# -- build / test / lint / allowlisted commands ------------------------------


def test_run_tests_pytest_and_degradation(unlocked: Path, monkeypatch: pytest.MonkeyPatch):
    result = build_test_tools.run_tests(
        framework="pytest", target="app", args=["-q"], timeout_sec=60, approve=True
    )
    assert result["ok"] is True, result
    data = result["data"]
    assert data["available"] is True
    assert data["framework"] == "pytest"
    assert data["exit_code"] == 0
    assert data["passed"] >= 1
    assert data["failed"] == 0

    assert build_test_tools.run_tests(framework="bogus", approve=True)["ok"] is False
    assert build_test_tools.run_tests(framework="pytest", approve=False)["ok"] is False

    monkeypatch.setattr(build_test_tools.shutil, "which", lambda name: None)
    npm_missing = build_test_tools.run_tests(framework="npm", target="app", approve=True)
    assert npm_missing["ok"] is True
    assert npm_missing["data"]["available"] is False


def test_run_linter_and_typecheck(unlocked: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(build_test_tools.shutil, "which", lambda name: None)
    none_available = build_test_tools.run_linter_and_typecheck("app", "auto", approve=True)
    assert none_available["ok"] is True
    assert none_available["data"]["available"] is False
    assert none_available["data"]["diagnostics"] == []

    ruff_json = json.dumps(
        [
            {
                "code": "F401",
                "message": "unused import",
                "filename": str(unlocked / "app" / "main.py"),
                "location": {"row": 1, "column": 1},
            }
        ]
    )
    monkeypatch.setattr(
        build_test_tools.shutil,
        "which",
        lambda name: "/usr/bin/ruff" if name == "ruff" else None,
    )

    def fake_run(argv: list[str], **kwargs: Any) -> dict[str, Any]:
        return {
            "argv": argv,
            "cwd": str(unlocked),
            "exit_code": 1,
            "stdout": ruff_json,
            "stderr": "",
            "truncated": False,
            "timed_out": False,
            "missing": False,
            "duration_ms": 1,
        }

    monkeypatch.setattr(build_test_tools, "run_command", fake_run)
    result = build_test_tools.run_linter_and_typecheck("app", "ruff", approve=True)
    assert result["ok"] is True, result
    data = result["data"]
    assert data["available"] is True
    assert data["count"] == 1
    diag = data["diagnostics"][0]
    assert diag["code"] == "F401"
    assert diag["path"] == "app/main.py"
    assert diag["line"] == 1 and diag["column"] == 1
    assert diag["tool"] == "ruff"
    assert build_test_tools.run_linter_and_typecheck("app", "bogus", approve=True)["ok"] is False
    assert build_test_tools.run_linter_and_typecheck("app", "ruff", approve=False)["ok"] is False


def test_run_build_and_allowlisted_cmd(unlocked: Path, monkeypatch: pytest.MonkeyPatch):
    (unlocked / "package.json").write_text(
        json.dumps({"scripts": {"build": "echo built"}}), encoding="utf-8"
    )
    monkeypatch.setattr(
        build_test_tools.shutil,
        "which",
        lambda name: "/usr/bin/npm" if name == "npm" else None,
    )

    def fake_run(argv: list[str], **kwargs: Any) -> dict[str, Any]:
        return {
            "argv": argv,
            "cwd": str(unlocked),
            "exit_code": 0,
            "stdout": "built ok\n",
            "stderr": "",
            "truncated": False,
            "timed_out": False,
            "missing": False,
            "duration_ms": 1,
        }

    monkeypatch.setattr(build_test_tools, "run_command", fake_run)
    built = build_test_tools.run_build("npm", approve=True)
    assert built["ok"] is True, built
    assert built["data"]["available"] is True
    assert built["data"]["build_tool"] == "npm"
    assert built["data"]["stdout"] == "built ok\n"
    assert build_test_tools.run_build("cargo", approve=True)["ok"] is True
    assert build_test_tools.run_build("cargo", approve=True)["data"]["available"] is False
    assert build_test_tools.run_build("bogus", approve=True)["ok"] is False
    assert build_test_tools.run_build("npm", approve=False)["ok"] is False

    monkeypatch.setattr(build_test_tools, "run_command", lambda argv, **kw: {
        "stdout": "hello\n",
        "stderr": "",
        "exit_code": 0,
        "truncated": False,
        "timed_out": False,
        "missing": False,
    })
    allowed = build_test_tools.run_allowlisted_cmd("python3", ["-c", "print(1)"], approve=True)
    assert allowed["ok"] is True, allowed
    blocked = build_test_tools.run_allowlisted_cmd("rm", ["-rf", "/"], approve=True)
    assert blocked["ok"] is False
    assert "allowlist" in (blocked["error"] or "").lower()
    path_cmd = build_test_tools.run_allowlisted_cmd("/bin/sh", ["-c", "id"], approve=True)
    assert path_cmd["ok"] is False
    assert build_test_tools.run_allowlisted_cmd("python3", ["-c", "print(1)"], approve=False)[
        "ok"
    ] is False


# -- runtime tools -----------------------------------------------------------


def test_background_process_lifecycle(unlocked: Path):
    name = "test-bg"
    script = (
        "import sys, time; print('ready-line', flush=True); "
        "print('err-line', file=sys.stderr, flush=True); time.sleep(30)"
    )
    try:
        started = runtime_tools.start_background_process(
            name, "python3", ["-c", script], approve=True
        )
        assert started["ok"] is True, started
        assert started["data"]["running"] is True
        assert isinstance(started["data"]["pid"], int)

        duplicate = runtime_tools.start_background_process(
            name, "python3", ["-c", "print('x')"], approve=True
        )
        assert duplicate["ok"] is False

        logs: dict[str, Any] = {}
        for _ in range(50):
            logs = runtime_tools.read_process_logs(name, tail_lines=10)
            if "ready-line" in logs["data"]["stdout"]:
                break
            time.sleep(0.05)
        assert logs["ok"] is True, logs
        assert "ready-line" in logs["data"]["stdout"]
        assert "err-line" in logs["data"]["stderr"]
        assert logs["data"]["status"] == "running"

        stopped = runtime_tools.stop_background_process(name, approve=True)
        assert stopped["ok"] is True, stopped
        assert stopped["data"]["stopped"] is True
        assert runtime_tools.read_process_logs(name)["ok"] is False
    finally:
        runtime_tools.cleanup_all_processes()


def test_runtime_tool_security_and_gating(unlocked: Path):
    assert runtime_tools.start_background_process(
        "bad-sh", "sh", ["-c", "echo x"], approve=True
    )["ok"] is False
    assert runtime_tools.start_background_process(
        "bad-path", "/bin/sh", ["-c", "echo x"], approve=True
    )["ok"] is False
    assert runtime_tools.start_background_process(
        "bad-cwd", "python3", ["-c", "print(1)"], cwd="../", approve=True
    )["ok"] is False
    assert runtime_tools.start_background_process(
        "ok-name", "python3", ["-c", "print(1)"], approve=False
    )["ok"] is False
    assert runtime_tools.read_process_logs("never-existed")["ok"] is False
    assert runtime_tools.stop_background_process("never-existed", approve=True)["ok"] is False
    assert runtime_tools.port_and_process_check(0)["ok"] is False


# -- context tools -----------------------------------------------------------


def test_scratchpad_upsert_update_search(
    unlocked: Path, monkeypatch: pytest.MonkeyPatch
):
    db_path = unlocked / "data" / "memory.db"
    monkeypatch.setenv("BRIDGE_MEMORY_DB", str(db_path))

    empty = context_tools.scratchpad_search("design")
    assert empty["ok"] is True
    assert empty["data"]["available"] is False
    assert empty["data"]["records"] == []

    created = context_tools.scratchpad_upsert(
        "design.note", "use sqlite", tags=["arch", "db"], approve=True
    )
    assert created["ok"] is True, created
    assert created["data"]["created"] is True

    found = context_tools.scratchpad_search("sqlite", limit=5)
    assert found["ok"] is True, found
    assert found["data"]["available"] is True
    record = next(item for item in found["data"]["records"] if item["key"] == "design.note")
    assert record["value"] == "use sqlite"
    assert record["tags"] == ["arch", "db"]

    updated = context_tools.scratchpad_upsert(
        "design.note", "use sqlite and wal", approve=True
    )
    assert updated["ok"] is True, updated
    assert updated["data"]["updated"] is True
    after = context_tools.scratchpad_search("wal", limit=5)
    record = next(item for item in after["data"]["records"] if item["key"] == "design.note")
    assert record["value"] == "use sqlite and wal"
    assert record["tags"] == []

    assert context_tools.scratchpad_upsert("bad key!", "x", approve=True)["ok"] is False
    assert context_tools.scratchpad_upsert("design.note", "x", approve=False)["ok"] is False


def test_sqlite_inspect_readonly_and_safe_sql(unlocked: Path):
    db_path = unlocked / "app" / "inspect.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE items (id INTEGER, name TEXT)")
        conn.execute("INSERT INTO items VALUES (1, 'alpha')")
        conn.commit()

    selected = context_tools.sqlite_inspect(
        "app/inspect.db", "SELECT id, name FROM items WHERE id = ?", params=[1]
    )
    assert selected["ok"] is True, selected
    assert selected["data"]["rows"] == [{"id": 1, "name": "alpha"}]
    assert selected["data"]["mode"] == "ro"
    explained = context_tools.sqlite_inspect("app/inspect.db", "EXPLAIN SELECT * FROM items")
    assert explained["ok"] is True

    blocked_statements = (
        "INSERT INTO items VALUES (2, 'beta')",
        "UPDATE items SET name = 'x'",
        "DELETE FROM items",
        "DROP TABLE items",
        "ALTER TABLE items ADD COLUMN z INT",
        "CREATE TABLE evil (x INT)",
        "ATTACH DATABASE 'evil.db' AS evil",
        "DETACH DATABASE evil",
        "VACUUM",
        "PRAGMA table_info(items)",
        "PRAGMA writable_schema = ON",
        "SELECT 1; DROP TABLE items",
        "SELECT 1; SELECT 2",
        "-- comment\nDELETE FROM items",
    )
    for sql in blocked_statements:
        blocked = context_tools.sqlite_inspect("app/inspect.db", sql)
        assert blocked["ok"] is False, sql
    assert context_tools.sqlite_inspect("../outside.db", "SELECT 1")["ok"] is False
    with sqlite3.connect(str(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
