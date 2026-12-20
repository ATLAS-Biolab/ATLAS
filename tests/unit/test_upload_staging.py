from __future__ import annotations

import errno
import io
import os
import time

import pytest
from core.filesystem import upload_staging
from core.filesystem.upload_staging import (
    MAX_UPLOAD_FILENAME_BYTES,
    UploadFilenameTooLongError,
    UploadIncompleteError,
    UploadMetadata,
    UploadPlanError,
    create_upload_session,
    finalize_upload,
    normalize_upload_filename,
    received_chunks,
    staging_root,
    sweep_stale_uploads,
    write_chunk,
)

DAY = 24 * 3600


def _metadata(tmp_path, *, total_size: int, chunk_size: int) -> UploadMetadata:
    return UploadMetadata(
        user_id="u1",
        target_path="/workspace/out.bin",
        target_file=str(tmp_path / "ws" / "out.bin"),
        total_size=total_size,
        chunk_size=chunk_size,
        total_chunks=max(1, -(-total_size // chunk_size)),
    )


def _session(tmp_path, upload: str, metadata: UploadMetadata):
    upload_dir = staging_root(tmp_path) / metadata.user_id / upload
    create_upload_session(str(tmp_path), upload_dir, metadata)
    return upload_dir


def _age(upload_dir, seconds: float, now: float, *names: str) -> None:
    stamp = now - seconds
    for name in names:
        os.utime(upload_dir / name if name else upload_dir, (stamp, stamp))


def test_sweep_removes_only_idle_sessions_and_empty_user_dirs(tmp_path) -> None:
    now = time.time()
    meta = _metadata(tmp_path, total_size=4, chunk_size=4)
    stale = _session(tmp_path, "old_upload_0001", meta)
    fresh = _session(tmp_path, "live_upload_001", meta.model_copy(update={"user_id": "u2"}))
    _age(stale, DAY + 60, now, "data.part", "metadata.json", "")

    removed = sweep_stale_uploads(tmp_path, ttl_seconds=DAY, now=now)

    assert removed == [stale]
    assert not stale.parent.exists()
    assert fresh.is_dir()


def test_recent_chunk_write_keeps_an_old_session_alive(tmp_path) -> None:
    now = time.time()
    upload_dir = _session(
        tmp_path, "slow_upload_001", _metadata(tmp_path, total_size=4, chunk_size=4)
    )
    _age(upload_dir, DAY * 3, now, "metadata.json", "")
    _age(upload_dir, 60, now, "data.part")

    assert sweep_stale_uploads(tmp_path, ttl_seconds=DAY, now=now) == []
    assert upload_dir.is_dir()


def test_sweep_without_staging_root_is_noop(tmp_path) -> None:
    assert sweep_stale_uploads(tmp_path, ttl_seconds=DAY) == []


def test_chunks_land_at_their_offsets_in_any_order(tmp_path) -> None:
    meta = _metadata(tmp_path, total_size=10, chunk_size=4)
    upload_dir = _session(tmp_path, "offset_upload_1", meta)
    for index, body in ((2, b"89"), (0, b"0123"), (1, b"4567")):
        write_chunk(upload_dir, meta, index, io.BytesIO(body))
    assert received_chunks(upload_dir, meta.total_chunks) == [0, 1, 2]

    assert finalize_upload(upload_dir, meta) == 10
    assert (tmp_path / "ws" / "out.bin").read_bytes() == b"0123456789"
    assert not upload_dir.exists()


def test_rejected_chunk_never_touches_neighbour_bytes(tmp_path) -> None:
    meta = _metadata(tmp_path, total_size=8, chunk_size=4)
    upload_dir = _session(tmp_path, "spill_upload_01", meta)
    write_chunk(upload_dir, meta, 1, io.BytesIO(b"WXYZ"))
    with pytest.raises(UploadPlanError):
        write_chunk(upload_dir, meta, 0, io.BytesIO(b"abcdEFGH"))
    assert received_chunks(upload_dir, meta.total_chunks) == [1]
    assert (upload_dir / "data.part").read_bytes()[4:] == b"WXYZ"
    with pytest.raises(UploadIncompleteError):
        finalize_upload(upload_dir, meta)
    assert upload_dir.is_dir()


def test_cross_device_target_falls_back_to_copy(tmp_path, monkeypatch) -> None:
    meta = _metadata(tmp_path, total_size=3, chunk_size=3)
    upload_dir = _session(tmp_path, "exdev_upload_01", meta)
    write_chunk(upload_dir, meta, 0, io.BytesIO(b"abc"))
    real_replace = os.replace

    def replace(src, dst, **kwargs):
        if str(src).endswith("data.part"):
            raise OSError(errno.EXDEV, "cross-device link")
        real_replace(src, dst, **kwargs)

    monkeypatch.setattr(upload_staging.os, "replace", replace)
    assert finalize_upload(upload_dir, meta) == 3
    target = tmp_path / "ws" / "out.bin"
    assert target.read_bytes() == b"abc"
    assert not list(target.parent.glob(".*.atlasupload"))


def test_normalize_upload_filename_preserves_valid_and_clamps_overlong_utf8() -> None:
    exact_255 = "a" * 251 + ".pdf"
    assert len(exact_255.encode("utf-8")) == MAX_UPLOAD_FILENAME_BYTES
    assert normalize_upload_filename(exact_255) == exact_255

    # 100 CJK chars + ".pdf" = 304 UTF-8 bytes (valid on macOS APFS, ENAMETOOLONG on Linux/NAS).
    cjk_a = "文献" * 50 + "-正文.pdf"
    cjk_b = "文献" * 50 + "-补充.pdf"
    short_a = normalize_upload_filename(cjk_a)
    short_b = normalize_upload_filename(cjk_b)
    assert len(short_a.encode("utf-8")) <= MAX_UPLOAD_FILENAME_BYTES
    assert len(short_b.encode("utf-8")) <= MAX_UPLOAD_FILENAME_BYTES
    assert short_a.endswith(".pdf")
    assert short_b.endswith(".pdf")
    assert short_a == normalize_upload_filename(cjk_a)
    assert short_a != short_b

    # Compound extensions stay intact after clamping.
    compound = "化合物库_" * 30 + ".sdf.gz"
    short_compound = normalize_upload_filename(compound)
    assert len(short_compound.encode("utf-8")) <= MAX_UPLOAD_FILENAME_BYTES
    assert short_compound.endswith(".sdf.gz")

    # Absurdly long extension falls back safely without exceeding the byte limit.
    weird_ext = "a." + "x" * 300
    short_weird = normalize_upload_filename(weird_ext)
    assert len(short_weird.encode("utf-8")) <= MAX_UPLOAD_FILENAME_BYTES

    for invalid in ("", "   ", ".", "..", ".memory", "a\\b.pdf", "bad\x00.pdf"):
        with pytest.raises(UploadPlanError):
            normalize_upload_filename(invalid)


def test_cross_device_copy_supports_255_byte_target_name(tmp_path, monkeypatch) -> None:
    name_255 = "x" * 251 + ".pdf"
    meta = UploadMetadata(
        user_id="u1",
        target_path=f"/workspace/{name_255}",
        target_file=str(tmp_path / "ws" / name_255),
        total_size=4,
        chunk_size=4,
        total_chunks=1,
    )
    upload_dir = _session(tmp_path, "exdev_long_01", meta)
    write_chunk(upload_dir, meta, 0, io.BytesIO(b"%PDF"))
    real_replace = os.replace

    def replace(src, dst, **kwargs):
        if str(src).endswith("data.part"):
            raise OSError(errno.EXDEV, "cross-device link")
        real_replace(src, dst, **kwargs)

    monkeypatch.setattr(upload_staging.os, "replace", replace)
    assert finalize_upload(upload_dir, meta) == 4
    assert (tmp_path / "ws" / name_255).read_bytes() == b"%PDF"


def test_finalize_maps_enametoolong_to_domain_error(tmp_path, monkeypatch) -> None:
    meta = _metadata(tmp_path, total_size=3, chunk_size=3)
    upload_dir = _session(tmp_path, "nametoolong_1", meta)
    write_chunk(upload_dir, meta, 0, io.BytesIO(b"abc"))

    def fail_lstat(*args, **kwargs):
        raise OSError(errno.ENAMETOOLONG, "File name too long")

    monkeypatch.setattr(upload_staging.os, "lstat", fail_lstat)
    with pytest.raises(UploadFilenameTooLongError):
        finalize_upload(upload_dir, meta)
