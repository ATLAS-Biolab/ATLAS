"""Sandbox in-container file helper path rules (deploy/sandbox/atlas_fs.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "sandbox" / "atlas_fs.py"


@pytest.fixture
def atlas_fs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    spec = importlib.util.spec_from_file_location("atlas_fs_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    roots = {name: (tmp_path / name).resolve() for name in ("workspace", "shared")}
    for root in roots.values():
        root.mkdir()
    monkeypatch.setattr(module, "WORKSPACE", roots["workspace"])
    monkeypatch.setattr(module, "_WRITABLE_ROOTS", {"workspace": roots["workspace"]})
    monkeypatch.setattr(module, "_READONLY_ROOTS", {"shared": roots["shared"]})
    return module, roots


def test_shared_is_readable_but_never_writable(atlas_fs) -> None:
    module, roots = atlas_fs
    shared = roots["shared"]
    assert module._path("/shared/report.md") == shared / "report.md"
    assert module._path("/shared") == shared
    assert module._display(shared / "report.md") == "/shared/report.md"
    with pytest.raises(ValueError, match="read-only"):
        module._path("/shared/report.md", writable=True)
    with pytest.raises(ValueError, match="stay under /shared"):
        module._path("/shared/../workspace/x")
    with pytest.raises(ValueError, match="must start with"):
        module._path("/sharedX/report.md")


def test_data_disk_is_writable(atlas_fs, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    module, roots = atlas_fs
    data = tmp_path / "personal"
    data.mkdir()
    monkeypatch.setattr(module, "DATA", data)
    monkeypatch.setattr(module, "_WRITABLE_ROOTS", {"workspace": roots["workspace"], "data": data})
    written = module._write({"path": "/data/a.txt", "content": "hi"})
    assert written["summary"].startswith("Wrote")
    assert (data / "a.txt").read_text(encoding="utf-8") == "hi"
    assert module._display(data / "a.txt") == "/data/a.txt"
    with pytest.raises(ValueError, match="stay under /data"):
        module._path("/data/../workspace/x")


def test_ls_lists_dirs_with_slash_and_files_with_size_and_mtime(atlas_fs) -> None:
    from core.tools.builtin.filesystem import _ls_line

    module, roots = atlas_fs
    shared = roots["shared"]
    (shared / "skills").mkdir()
    (shared / "deploy.pdf").write_bytes(b"x" * 328_671)
    (shared / "a.txt").write_text("hi")

    lines = module._ls({"path": "/shared"})["details"].splitlines()

    assert lines[0] == "skills/"
    assert lines[1].startswith("a.txt  2 B  ")
    assert lines[2].startswith("deploy.pdf  321.0 KB  ")
    # 宿主 LsTool 与沙箱 atlas_fs 必须同格式，模型才不会按运行位置看到两种输出。
    assert [
        _ls_line(p) for p in sorted(shared.iterdir(), key=lambda p: (not p.is_dir(), p.name))
    ] == lines


def test_control_internal_dirs_blocked_but_jobs_remains_readable(atlas_fs) -> None:
    module, roots = atlas_fs
    ws = roots["workspace"]
    (ws / ".hpc").mkdir()
    (ws / ".hpc" / "jobs.json").write_text('{"jobs": []}', encoding="utf-8")
    (ws / ".todos").mkdir()
    (ws / ".todos" / "todos.json").write_text("[]", encoding="utf-8")
    (ws / ".artifacts").mkdir()
    (ws / ".artifacts" / "index.jsonl").write_text("", encoding="utf-8")
    (ws / ".jobs" / "exec_1").mkdir(parents=True)
    (ws / ".jobs" / "exec_1" / "stdout.log").write_text("spill line 1\n", encoding="utf-8")
    (ws / "visible.txt").write_text("ok\n", encoding="utf-8")

    for forbidden in (
        "/workspace/.hpc/jobs.json",
        "/workspace/.todos/todos.json",
        "/workspace/.artifacts/index.jsonl",
    ):
        with pytest.raises(ValueError, match="internal"):
            module._path(forbidden)

    ls_out = module._ls({"path": "/workspace"})["details"]
    assert ".hpc" not in ls_out
    assert ".todos" not in ls_out
    assert ".artifacts" not in ls_out
    assert "visible.txt" in ls_out

    # .jobs stays readable so agents can inspect spilled outputs & background logs.
    read_out = module._read({"path": "/workspace/.jobs/exec_1/stdout.log"})
    assert "1|spill line 1" in read_out["details"]

    grep_out = module._grep({"path": "/workspace", "pattern": "jobs|spill|ok"})
    assert ".hpc" not in grep_out["details"]
    assert "/workspace/.jobs/exec_1/stdout.log" in grep_out["details"]


def test_bounded_read_edit_and_grep_prevent_oom(atlas_fs, monkeypatch: pytest.MonkeyPatch) -> None:
    module, roots = atlas_fs
    ws = roots["workspace"]

    # 1. Single huge line without newlines is bounded by MAX_LINE_BYTES & MAX_READ_OUTPUT_BYTES.
    monkeypatch.setattr(module, "MAX_LINE_BYTES", 256)
    monkeypatch.setattr(module, "MAX_READ_OUTPUT_BYTES", 1024)
    big_single_line = ws / "huge.fastq"
    big_single_line.write_bytes(b"A" * 20_000)
    res = module._read({"path": "/workspace/huge.fastq", "offset": 1, "limit": 10})
    assert "truncated" in res["summary"]
    assert len(res["details"]) < 2048

    # 2. Multi-line file streams only requested offset slice and caps output bytes.
    many_lines = ws / "many.csv"
    many_lines.write_text("\n".join(f"row_{i},{'x' * 60}" for i in range(1, 200)), encoding="utf-8")
    res_slice = module._read({"path": "/workspace/many.csv", "offset": 150, "limit": 50})
    assert res_slice["details"].startswith("150|row_150,")
    assert len(res_slice["details"].encode("utf-8")) <= 1500
    assert "truncated" in res_slice["summary"]

    # 3. _edit / _multi_edit reject files exceeding MAX_EDIT_FILE_BYTES before loading.
    monkeypatch.setattr(module, "MAX_EDIT_FILE_BYTES", 500)
    with pytest.raises(ValueError, match="too large"):
        module._edit({"path": "/workspace/many.csv", "old_string": "row_1", "new_string": "r1"})
    with pytest.raises(ValueError, match="too large"):
        module._multi_edit(
            {"path": "/workspace/many.csv", "edits": [{"old_string": "row_1", "new_string": "r1"}]}
        )

    # 4. _grep skips binary files and oversized files cleanly.
    monkeypatch.setattr(module, "MAX_GREP_FILE_BYTES", 500)
    (ws / "bin.dat").write_bytes(b"\x00\x01needle\x02")
    (ws / "small.txt").write_text("hello needle\n", encoding="utf-8")
    grep_res = module._grep({"path": "/workspace", "pattern": "needle"})
    assert "/workspace/small.txt:1:hello needle" in grep_res["details"]
    assert "bin.dat" not in grep_res["details"]
    assert "skipped" in grep_res["summary"]


@pytest.mark.asyncio
async def test_host_filesystem_tools_enforce_same_bounds_and_internal_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.tools.base import CancelToken, ToolExecutionContext
    from core.tools.builtin import filesystem as fs_mod
    from core.tools.paths import session_scope, workspace_root
    from core.tools.registry import ToolRegistry

    scope = session_scope("u1", "s1")
    ws = workspace_root(str(tmp_path), scope)
    (ws / ".jobs" / "j1").mkdir(parents=True)
    (ws / ".jobs" / "j1" / "stdout.log").write_text("bg output ok\n", encoding="utf-8")
    (ws / ".hpc").mkdir()
    (ws / ".hpc" / "jobs.json").write_text("secret", encoding="utf-8")
    (ws / "big.txt").write_bytes(b"B" * 4096)

    ctx = ToolExecutionContext(
        user_id="u1",
        username="u1",
        session_id="s1",
        storage_root=str(tmp_path),
        workspace_scope=scope,
        connection_id=None,
        container_name=None,
        registry=ToolRegistry(),
        ports={},
        cancel=CancelToken(),
    )

    # .hpc blocked, .jobs readable.
    read_tool = fs_mod.FileReadTool()
    blocked = [
        out
        async for out in read_tool.call({"path": "/workspace/.hpc/jobs.json", "remark": "x"}, ctx)
    ][0]
    assert blocked.is_error
    assert "internal" in blocked.details

    allowed = [
        out
        async for out in read_tool.call(
            {"path": "/workspace/.jobs/j1/stdout.log", "remark": "x"}, ctx
        )
    ][0]
    assert not allowed.is_error
    assert "bg output ok" in allowed.details

    # Host FileEditTool refuses oversized file before read_text().
    monkeypatch.setattr(fs_mod, "MAX_EDIT_FILE_BYTES", 512)
    edit_tool = fs_mod.FileEditTool()
    too_big = [
        out
        async for out in edit_tool.call(
            {"path": "/workspace/big.txt", "old_string": "B", "new_string": "C", "remark": "x"},
            ctx,
        )
    ][0]
    assert too_big.is_error
    assert "too large" in too_big.details

    # .jobs is read-only: write/edit to .jobs must fail closed.
    write_tool = fs_mod.FileWriteTool()
    ro_write = [
        out
        async for out in write_tool.call(
            {"path": "/workspace/.jobs/j1/stdout.log", "content": "tamper", "remark": "x"},
            ctx,
        )
    ][0]
    assert ro_write.is_error
    assert "read-only" in ro_write.details

    # Host GlobTool rejects parent traversal (../*) and skips symlinks.
    (tmp_path / "outside.txt").write_text("escape", encoding="utf-8")
    (ws / "link_out").symlink_to(tmp_path)
    glob_tool = fs_mod.GlobTool()
    trav = [out async for out in glob_tool.call({"path": "/workspace", "pattern": "../../*"}, ctx)][
        0
    ]
    assert trav.is_error
    ok_glob = [out async for out in glob_tool.call({"path": "/workspace", "pattern": "**/*"}, ctx)][
        0
    ]
    assert not ok_glob.is_error
    assert "outside.txt" not in ok_glob.details
    assert ".hpc" not in ok_glob.details


def test_atlas_fs_blocks_jobs_writes_glob_traversal_and_office_zip_bomb(
    atlas_fs, monkeypatch: pytest.MonkeyPatch
) -> None:
    import zipfile

    module, roots = atlas_fs
    ws = roots["workspace"]
    (ws / ".jobs" / "j1").mkdir(parents=True)
    (ws / ".jobs" / "j1" / "stdout.log").write_text("ok", encoding="utf-8")

    # .jobs cannot be written or edited.
    with pytest.raises(ValueError, match="read-only"):
        module._write({"path": "/workspace/.jobs/j1/stdout.log", "content": "tamper"})
    with pytest.raises(ValueError, match="read-only"):
        module._edit(
            {"path": "/workspace/.jobs/j1/stdout.log", "old_string": "ok", "new_string": "bad"}
        )

    # Glob rejects parent traversal and matches top-level vs recursive globs accurately.
    (ws / "top.py").write_text("x", encoding="utf-8")
    (ws / "sub").mkdir()
    (ws / "sub" / "nested.py").write_text("y", encoding="utf-8")
    with pytest.raises(ValueError, match="traverse"):
        module._glob({"path": "/workspace", "pattern": "../shared/*"})
    top_only = module._glob({"path": "/workspace", "pattern": "*.py"})["details"].splitlines()
    assert top_only == ["/workspace/top.py"]
    recursive = module._glob({"path": "/workspace", "pattern": "**/*.py"})["details"].splitlines()
    assert recursive == ["/workspace/sub/nested.py", "/workspace/top.py"]

    # Office zip-bomb guard rejects archives whose uncompressed payload exceeds cap.
    bomb = ws / "bomb.docx"
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"0" * (2 * 1024 * 1024))
    monkeypatch.setattr(module, "MAX_DOCUMENT_ZIP_UNCOMPRESSED_BYTES", 512 * 1024)
    with pytest.raises(ValueError, match="uncompressed payload is too large"):
        module._extract_document(bomb)
