from __future__ import annotations

import hashlib
from urllib.parse import parse_qs, urlparse

import pytest
from apps.web_api.app_factory import create_app
from core.tools.paths import WorkspaceScope, session_scope, workspace_root
from fastapi.testclient import TestClient
from tests.conftest import register_and_login, seed_legacy_daily_session


@pytest.fixture
def client(tmp_path):
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    app = create_app(dsn=dsn)
    with TestClient(app) as test_client:
        yield test_client


def _member_scope(client: TestClient, headers: dict, project_id: str) -> WorkspaceScope:
    user_id = client.get("/api/auth/me", headers=headers).json()["user"]["id"]
    member = client.portal.call(client.app.state.container.projects.get_member, project_id, user_id)
    return member.workspace_scope()


def test_daily_session_filesystem_scope_isolated_by_session(client: TestClient) -> None:
    headers = register_and_login(client, "fs-daily")
    first = seed_legacy_daily_session(client, headers, "Daily one")
    second = seed_legacy_daily_session(client, headers, "Daily two")

    written = client.post(
        "/api/filesystem/write",
        headers=headers,
        json={
            "path": "/workspace/artifacts/result.txt",
            "content": "first session artifact",
            "session_id": first["id"],
        },
    )
    assert written.status_code == 200

    own_preview = client.get(
        "/api/filesystem/raw",
        headers=headers,
        params={"path": "/workspace/artifacts/result.txt", "session_id": first["id"]},
    )
    assert own_preview.status_code == 200
    assert own_preview.text == "first session artifact"

    other_preview = client.get(
        "/api/filesystem/raw",
        headers=headers,
        params={"path": "/workspace/artifacts/result.txt", "session_id": second["id"]},
    )
    assert other_preview.status_code == 404


def test_project_filesystem_scope_shared_by_project_sessions(client: TestClient) -> None:
    headers = register_and_login(client, "fs-proj")
    project = client.post(
        "/api/projects",
        headers=headers,
        json={"name": "Shared Project", "slug": "shared-project"},
    ).json()["project"]
    first = client.post(
        "/api/sessions",
        headers=headers,
        json={"title": "Project one", "project_id": project["id"]},
    ).json()
    second = client.post(
        "/api/sessions",
        headers=headers,
        json={"title": "Project two", "project_id": project["id"]},
    ).json()

    written = client.post(
        "/api/filesystem/write",
        headers=headers,
        json={
            "path": "/workspace/artifacts/shared.txt",
            "content": "shared artifact",
            "project_id": project["id"],
        },
    )
    assert written.status_code == 200

    preview = client.get(
        "/api/filesystem/raw",
        headers=headers,
        params={
            "path": "/workspace/artifacts/shared.txt",
            "project_id": project["id"],
            "session_id": second["id"],
        },
    )
    assert first["project_id"] == project["id"]
    assert preview.status_code == 200
    assert preview.text == "shared artifact"


def test_internal_memory_directory_hidden_from_filesystem_api(client: TestClient) -> None:
    headers = register_and_login(client, "fsmem-hid")
    project = client.post(
        "/api/projects",
        headers=headers,
        json={"name": "Memory Hidden", "slug": "memory-hidden"},
    ).json()["project"]
    scope = _member_scope(client, headers, project["id"])
    legacy = workspace_root(client.app.state.container.filesystem.storage_root, scope) / ".memory"
    legacy.mkdir(parents=True, exist_ok=True)
    (legacy / "memories.jsonl").write_text('{"content": "internal memory"}\n', encoding="utf-8")
    # Platform metadata dir (event_log / team_runs) must stay hidden from UI listing.
    atlas_dir = (
        workspace_root(client.app.state.container.filesystem.storage_root, scope)
        / ".atlas"
        / "runs"
    )
    atlas_dir.mkdir(parents=True, exist_ok=True)
    (atlas_dir / "event_log.jsonl").write_text("{}\n", encoding="utf-8")

    blocked = client.post(
        "/api/filesystem/write",
        headers=headers,
        json={
            "path": "/workspace/.memory/memories.jsonl",
            "content": "internal",
            "project_id": project["id"],
        },
    )
    assert blocked.status_code == 400

    listing = client.get(
        "/api/filesystem/list",
        headers=headers,
        params={"path": "/workspace", "project_id": project["id"]},
    )
    assert listing.status_code == 200
    names = {item["name"] for item in listing.json()["items"]}
    assert ".memory" not in names
    assert ".atlas" not in names

    for internal in ("/workspace/.memory/memories.jsonl", "/workspace/.atlas/runs/event_log.jsonl"):
        raw = client.get(
            "/api/filesystem/raw",
            headers=headers,
            params={"path": internal, "project_id": project["id"]},
        )
        assert raw.status_code == 404


def test_preview_accepts_absolute_path_under_session_scope(client: TestClient) -> None:
    headers = register_and_login(client, "fs-absprev")
    me = client.get("/api/auth/me", headers=headers).json()
    user_id = me["user"]["id"]
    session = seed_legacy_daily_session(client, headers, "abs")

    written = client.post(
        "/api/filesystem/write",
        headers=headers,
        json={
            "path": "/workspace/notes.md",
            "content": "from worker",
            "session_id": session["id"],
        },
    )
    assert written.status_code == 200

    root = workspace_root(
        client.app.state.container.filesystem.storage_root,
        session_scope(user_id, session["id"]),
    )
    abs_path = str(root / "notes.md")

    preview = client.get(
        "/api/filesystem/raw",
        headers=headers,
        params={"path": abs_path, "session_id": session["id"]},
    )
    assert preview.status_code == 200
    assert preview.text == "from worker"


def test_raw_serves_untruncated_bytes_and_head_range(client: TestClient) -> None:
    headers = register_and_login(client, "fs-rawrange")
    session = seed_legacy_daily_session(client, headers, "range")
    body = "章" * 250_000
    written = client.post(
        "/api/filesystem/write",
        headers=headers,
        json={"path": "/workspace/report.md", "content": body, "session_id": session["id"]},
    )
    assert written.status_code == 200
    params = {"path": "/workspace/report.md", "session_id": session["id"]}
    total = len(body.encode("utf-8"))

    full = client.get("/api/filesystem/raw", headers=headers, params=params)
    assert full.status_code == 200
    assert full.content.decode("utf-8") == body

    head = client.get(
        "/api/filesystem/raw", headers={**headers, "Range": "bytes=0-1023"}, params=params
    )
    assert head.status_code == 206
    assert len(head.content) == 1024
    assert head.headers["content-range"] == f"bytes 0-1023/{total}"


def test_raw_etag_revalidation_returns_304_until_file_changes(client: TestClient) -> None:
    headers = register_and_login(client, "fs-rawetag")
    session = seed_legacy_daily_session(client, headers, "etag")

    def write(content: str) -> None:
        resp = client.post(
            "/api/filesystem/write",
            headers=headers,
            json={"path": "/workspace/page.html", "content": content, "session_id": session["id"]},
        )
        assert resp.status_code == 200

    write("<p>v1</p>")
    params = {"path": "/workspace/page.html", "session_id": session["id"]}
    first = client.get("/api/filesystem/raw", headers=headers, params=params)
    etag = first.headers["etag"]
    assert first.headers["cache-control"] == "private, no-cache"

    for tag in (etag, f"W/{etag}", f'"other", {etag}'):
        again = client.get(
            "/api/filesystem/raw", headers={**headers, "If-None-Match": tag}, params=params
        )
        assert again.status_code == 304
        assert again.content == b""
        assert again.headers["etag"] == etag

    write("<p>version two</p>")
    changed = client.get(
        "/api/filesystem/raw", headers={**headers, "If-None-Match": etag}, params=params
    )
    assert changed.status_code == 200
    assert changed.text == "<p>version two</p>"
    assert changed.headers["etag"] != etag


def test_preview_absolute_directory_returns_404_not_500(client: TestClient) -> None:
    headers = register_and_login(client, "fs-abs-dir")
    me = client.get("/api/auth/me", headers=headers).json()
    user_id = me["user"]["id"]
    session = seed_legacy_daily_session(client, headers, "dir")
    worktree = (
        workspace_root(
            client.app.state.container.filesystem.storage_root,
            session_scope(user_id, session["id"]),
        )
        / ".atlas/team_runs/run1/worktrees/agent"
    )
    worktree.mkdir(parents=True)

    preview = client.get(
        "/api/filesystem/raw",
        headers=headers,
        params={"path": str(worktree), "session_id": session["id"]},
    )
    assert preview.status_code == 404


def test_chunked_upload_saves_file_in_current_project_directory(client: TestClient) -> None:
    headers = register_and_login(client, "fsup-user")
    project = client.post(
        "/api/projects",
        headers=headers,
        json={"name": "Upload Project", "slug": "upload-project"},
    ).json()["project"]

    init = client.post(
        "/api/filesystem/uploads/init",
        headers=headers,
        json={
            "directory": "/workspace/uploads",
            "filename": "large.txt",
            "total_size": 11,
            "chunk_size": 6,
            "total_chunks": 2,
            "project_id": project["id"],
        },
    )
    assert init.status_code == 200, init.text
    upload_id = init.json()["upload_id"]

    first = client.post(
        "/api/filesystem/uploads/chunk",
        headers=headers,
        data={"upload_id": upload_id, "index": "0"},
        files={"chunk": ("chunk-0", b"hello ", "application/octet-stream")},
    )
    second = client.post(
        "/api/filesystem/uploads/chunk",
        headers=headers,
        data={"upload_id": upload_id, "index": "1"},
        files={"chunk": ("chunk-1", b"world", "application/octet-stream")},
    )
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text

    complete = client.post(
        "/api/filesystem/uploads/complete",
        headers=headers,
        json={"upload_id": upload_id},
    )
    assert complete.status_code == 200, complete.text
    assert complete.json()["path"] == "/workspace/uploads/large.txt"

    preview = client.get(
        "/api/filesystem/raw",
        headers=headers,
        params={"path": "/workspace/uploads/large.txt", "project_id": project["id"]},
    )
    assert preview.status_code == 200
    assert preview.text == "hello world"


def test_chunked_upload_cancel_cleans_staging(client: TestClient) -> None:
    headers = register_and_login(client, "fsup-cancel")
    project = client.post(
        "/api/projects",
        headers=headers,
        json={"name": "Cancel Project", "slug": "cancel-project"},
    ).json()["project"]
    init = client.post(
        "/api/filesystem/uploads/init",
        headers=headers,
        json={
            "directory": "/workspace",
            "filename": "big.bin",
            "total_size": 10,
            "chunk_size": 5,
            "total_chunks": 2,
            "project_id": project["id"],
        },
    )
    assert init.status_code == 200, init.text
    upload_id = init.json()["upload_id"]
    chunk = client.post(
        "/api/filesystem/uploads/chunk",
        headers=headers,
        data={"upload_id": upload_id, "index": "0"},
        files={"chunk": ("chunk-0", b"hello", "application/octet-stream")},
    )
    assert chunk.status_code == 200, chunk.text

    cancelled = client.post(
        "/api/filesystem/uploads/cancel",
        headers=headers,
        json={"upload_id": upload_id},
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["cancelled"] is True

    # Staging gone — complete must fail.
    complete = client.post(
        "/api/filesystem/uploads/complete",
        headers=headers,
        json={"upload_id": upload_id},
    )
    assert complete.status_code == 404

    # Idempotent cancel.
    again = client.post(
        "/api/filesystem/uploads/cancel",
        headers=headers,
        json={"upload_id": upload_id},
    )
    assert again.status_code == 200


def test_chunked_upload_requires_all_chunks(client: TestClient) -> None:
    headers = register_and_login(client, "fsup-miss")
    session = seed_legacy_daily_session(client, headers, "Upload")
    init = client.post(
        "/api/filesystem/uploads/init",
        headers=headers,
        json={
            "directory": "/workspace",
            "filename": "missing.txt",
            "total_size": 10,
            "chunk_size": 5,
            "total_chunks": 2,
            "session_id": session["id"],
        },
    )
    assert init.status_code == 200

    complete = client.post(
        "/api/filesystem/uploads/complete",
        headers=headers,
        json={"upload_id": init.json()["upload_id"]},
    )
    assert complete.status_code == 400
    assert "missing chunks" in complete.text


def test_chunked_upload_init_validates_plan_against_config(client: TestClient) -> None:
    headers = register_and_login(client, "fsup-plan")
    session = seed_legacy_daily_session(client, headers, "Upload")
    storage = client.app.state.container.settings.storage

    def init(total_size: int, chunk_size: int, total_chunks: int):
        return client.post(
            "/api/filesystem/uploads/init",
            headers=headers,
            json={
                "directory": "/workspace",
                "filename": "plan.bin",
                "total_size": total_size,
                "chunk_size": chunk_size,
                "total_chunks": total_chunks,
                "session_id": session["id"],
            },
        )

    too_large = init(storage.upload_max_file_bytes + 1, storage.upload_max_chunk_bytes, 1)
    assert too_large.status_code == 413
    assert too_large.json()["detail"] == {
        "code": "upload_too_large",
        "limit_bytes": storage.upload_max_file_bytes,
    }
    assert init(10, storage.upload_max_chunk_bytes + 1, 1).status_code == 400
    assert init(10, 5, 3).status_code == 400
    assert init(0, 5, 1).status_code == 200
    assert init(10, 5, 2).status_code == 200


def test_chunked_upload_resumes_with_exact_length_and_checksum(client: TestClient) -> None:
    headers = register_and_login(client, "fsup-resume")
    session = seed_legacy_daily_session(client, headers, "Upload")
    parts = [b"hello", b" worl", b"d!"]
    init = client.post(
        "/api/filesystem/uploads/init",
        headers=headers,
        json={
            "directory": "/workspace",
            "filename": "resume.bin",
            "total_size": 12,
            "chunk_size": 5,
            "total_chunks": 3,
            "session_id": session["id"],
        },
    )
    assert init.status_code == 200, init.text
    upload_id = init.json()["upload_id"]

    def send(index: int, body: bytes, sha256: str | None = None):
        data = {"upload_id": upload_id, "index": str(index)}
        if sha256 is not None:
            data["sha256"] = sha256
        return client.post(
            "/api/filesystem/uploads/chunk",
            headers=headers,
            data=data,
            files={"chunk": (f"chunk-{index}", body, "application/octet-stream")},
        )

    def received() -> list[int]:
        status = client.get(f"/api/filesystem/uploads/{upload_id}", headers=headers)
        assert status.status_code == 200, status.text
        return status.json()["received"]

    assert received() == []
    # Last chunk must be exactly the remainder, not merely <= chunk_size.
    assert send(2, b"d!!").status_code == 400
    assert send(2, b"d").status_code == 400
    assert send(2, parts[2], sha256=hashlib.sha256(parts[2]).hexdigest()).status_code == 200
    bad = send(0, parts[0], sha256=hashlib.sha256(b"other").hexdigest())
    assert bad.status_code == 422
    assert bad.json()["detail"] == {"code": "chunk_checksum_mismatch"}
    assert received() == [2]

    incomplete = client.post(
        "/api/filesystem/uploads/complete", headers=headers, json={"upload_id": upload_id}
    )
    assert incomplete.status_code == 400
    assert received() == [2]

    for index in (0, 1, 1):
        assert send(index, parts[index]).status_code == 200
    assert received() == [0, 1, 2]
    complete = client.post(
        "/api/filesystem/uploads/complete", headers=headers, json={"upload_id": upload_id}
    )
    assert complete.status_code == 200, complete.text
    assert complete.json()["size"] == 12
    raw = client.get(
        "/api/filesystem/raw",
        headers=headers,
        params={"path": "/workspace/resume.bin", "session_id": session["id"]},
    )
    assert raw.content == b"hello world!"
    gone = client.get(f"/api/filesystem/uploads/{upload_id}", headers=headers)
    assert gone.status_code == 404


def test_upload_status_is_owner_only(client: TestClient) -> None:
    owner = register_and_login(client, "fsup-own")
    session = seed_legacy_daily_session(client, owner, "Upload")
    init = client.post(
        "/api/filesystem/uploads/init",
        headers=owner,
        json={
            "directory": "/workspace",
            "filename": "mine.bin",
            "total_size": 4,
            "chunk_size": 4,
            "total_chunks": 1,
            "session_id": session["id"],
        },
    )
    upload_id = init.json()["upload_id"]
    other = register_and_login(client, "fsup-other")
    assert client.get(f"/api/filesystem/uploads/{upload_id}", headers=other).status_code == 404


def test_raw_url_token_allows_range_without_bearer(client: TestClient) -> None:
    headers = register_and_login(client, "fsraw-tok")
    project = client.post(
        "/api/projects",
        headers=headers,
        json={"name": "Media Project", "slug": "media-project"},
    ).json()["project"]
    payload = b"0123456789abcdef" * 64  # 1 KiB
    container = client.app.state.container
    user_id = client.get("/api/auth/me", headers=headers).json()["user"]["id"]
    member = client.portal.call(container.projects.get_member, project["id"], user_id)
    target = (
        workspace_root(container.filesystem.storage_root, member.workspace_scope()) / "clip.bin"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)

    minted = client.post(
        "/api/filesystem/raw-url",
        headers=headers,
        json={"path": "/workspace/clip.bin", "project_id": project["id"]},
    )
    assert minted.status_code == 200, minted.text
    url = minted.json()["url"]
    assert "access_token=" in url

    ranged = client.get(url, headers={"Range": "bytes=0-15"})
    assert ranged.status_code == 206
    assert ranged.content == payload[:16]
    assert ranged.headers.get("content-range", "").startswith("bytes 0-15/")

    download = client.get(
        "/api/filesystem/raw-url",
        headers=headers,
        params={"path": "/workspace/clip.bin", "project_id": project["id"], "download": "true"},
    )
    assert download.status_code == 200, download.text
    dl_url = download.json()["url"]
    assert "download=1" in dl_url
    saved = client.get(dl_url)
    assert saved.status_code == 200
    assert "attachment" in saved.headers.get("content-disposition", "").lower()
    assert saved.content == payload

    # Token without matching path/scope must fail.
    token = parse_qs(urlparse(url).query)["access_token"][0]
    bad = client.get(
        "/api/filesystem/raw",
        params={
            "path": "/workspace/other.bin",
            "project_id": project["id"],
            "access_token": token,
        },
    )
    assert bad.status_code == 401


def test_raw_url_and_raw_enforce_expected_sha256_integrity(client: TestClient) -> None:
    """History bubbles pin expected_sha256 so an overwritten same-name file returns 409."""
    import hashlib

    headers = register_and_login(client, "fs-raw-sha")
    project = client.post(
        "/api/projects",
        headers=headers,
        json={"name": "Sha Project", "slug": "sha-project"},
    ).json()["project"]
    original = b"\x89PNG\r\n\x1a\noriginal-image-bytes"
    original_sha = hashlib.sha256(original).hexdigest()
    container = client.app.state.container
    user_id = client.get("/api/auth/me", headers=headers).json()["user"]["id"]
    member = client.portal.call(container.projects.get_member, project["id"], user_id)
    target = (
        workspace_root(container.filesystem.storage_root, member.workspace_scope())
        / "uploads"
        / "shot.png"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(original)

    # Matching sha256 mints a raw URL carrying expected_sha256 and serves 200 with ETag.
    minted = client.get(
        "/api/filesystem/raw-url",
        headers=headers,
        params={
            "path": "/workspace/uploads/shot.png",
            "project_id": project["id"],
            "expected_sha256": original_sha,
        },
    )
    assert minted.status_code == 200, minted.text
    raw_url = minted.json()["url"]
    assert f"expected_sha256={original_sha}" in raw_url
    fetched = client.get(raw_url)
    assert fetched.status_code == 200
    assert fetched.content == original
    etag = fetched.headers["etag"]

    # Overwrite the file with different bytes under the exact same name.
    target.write_bytes(b"\x89PNG\r\n\x1a\nagent-placeholder-bytes-different-length")

    # Minting again returns 409 file_modified instead of serving the new image.
    minted_after = client.get(
        "/api/filesystem/raw-url",
        headers=headers,
        params={
            "path": "/workspace/uploads/shot.png",
            "project_id": project["id"],
            "expected_sha256": original_sha,
        },
    )
    assert minted_after.status_code == 409
    assert minted_after.json()["detail"]["code"] == "file_modified"

    # Even a previously minted URL (including ETag revalidation) must return 409, never 304/200.
    stale_fetch = client.get(raw_url, headers={"If-None-Match": etag})
    assert stale_fetch.status_code == 409
    assert stale_fetch.json()["detail"]["code"] == "file_modified"

    # Deleting the file returns 404.
    target.unlink()
    missing = client.get(
        "/api/filesystem/raw-url",
        headers=headers,
        params={
            "path": "/workspace/uploads/shot.png",
            "project_id": project["id"],
            "expected_sha256": original_sha,
        },
    )
    assert missing.status_code == 404

    # Malformed sha256 is rejected with 400.
    malformed = client.get(
        "/api/filesystem/raw-url",
        headers=headers,
        params={
            "path": "/workspace/uploads/shot.png",
            "project_id": project["id"],
            "expected_sha256": "not-a-sha",
        },
    )
    assert malformed.status_code == 400


def test_chunked_upload_rejects_internal_directory(client: TestClient) -> None:
    headers = register_and_login(client, "fsup-int")
    session = seed_legacy_daily_session(client, headers, "Upload")
    init = client.post(
        "/api/filesystem/uploads/init",
        headers=headers,
        json={
            "directory": "/workspace/.memory",
            "filename": "memories.jsonl",
            "total_size": 0,
            "chunk_size": 1,
            "total_chunks": 1,
            "session_id": session["id"],
        },
    )
    assert init.status_code == 400


def test_chunked_upload_clamps_overlong_utf8_filename_without_collision(client: TestClient) -> None:
    headers = register_and_login(client, "fsup-long")
    session = seed_legacy_daily_session(client, headers, "Long filename upload")

    def upload_pdf(filename: str, payload: bytes) -> str:
        init = client.post(
            "/api/filesystem/uploads/init",
            headers=headers,
            json={
                "directory": "/workspace/attachments",
                "filename": filename,
                "total_size": len(payload),
                "chunk_size": 1024,
                "total_chunks": 1,
                "session_id": session["id"],
            },
        )
        assert init.status_code == 200, init.text
        upload_id = init.json()["upload_id"]
        saved_path = init.json()["path"]
        chunk = client.post(
            "/api/filesystem/uploads/chunk",
            headers=headers,
            data={"upload_id": upload_id, "index": "0"},
            files={"chunk": ("chunk", payload, "application/octet-stream")},
        )
        assert chunk.status_code == 200, chunk.text
        complete = client.post(
            "/api/filesystem/uploads/complete",
            headers=headers,
            json={"upload_id": upload_id},
        )
        assert complete.status_code == 200, complete.text
        assert complete.json()["path"] == saved_path
        return saved_path

    # >255 UTF-8 bytes (legal on macOS APFS/Windows NTFS, fails Linux NAME_MAX without clamping).
    path_a = upload_pdf("非胆汁酸FXR激动剂临床前研究文献" * 8 + "-正文.pdf", b"%PDF-1.7-A")
    path_b = upload_pdf("非胆汁酸FXR激动剂临床前研究文献" * 8 + "-补充.pdf", b"%PDF-1.7-B")

    name_a = path_a.rsplit("/", 1)[-1]
    name_b = path_b.rsplit("/", 1)[-1]
    assert path_a != path_b
    assert name_a.endswith(".pdf") and name_b.endswith(".pdf")
    assert len(name_a.encode("utf-8")) <= 255
    assert len(name_b.encode("utf-8")) <= 255

    raw_a = client.get(
        "/api/filesystem/raw",
        headers=headers,
        params={"path": path_a, "session_id": session["id"]},
    )
    raw_b = client.get(
        "/api/filesystem/raw",
        headers=headers,
        params={"path": path_b, "session_id": session["id"]},
    )
    assert raw_a.status_code == 200 and raw_a.content == b"%PDF-1.7-A"
    assert raw_b.status_code == 200 and raw_b.content == b"%PDF-1.7-B"
