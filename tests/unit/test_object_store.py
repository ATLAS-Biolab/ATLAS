"""Object-store adapters: local FS, S3 SigV4, config-driven routing."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx
from core.providers.object_store import ObjectStoreError
from core.providers.object_store_clients import (
    LocalObjectStore,
    RoutedObjectStore,
    S3ObjectStore,
)
from core.providers.object_store_clients import router as router_module
from core.providers.object_store_clients.s3 import _derive_signing_key


class StubPlatformConfig:
    """最小 PlatformConfigService 替身：只有 get()。"""

    def __init__(self, values: dict[str, str] | None = None) -> None:
        self._values = dict(values or {})

    def get(self, key: str, default: Any = None) -> Any:
        return self._values.get(key, default)

    async def get_group_current(self, keys: Any) -> dict[str, Any]:
        return {key: self._values.get(key) for key in keys}


def _remote_values() -> dict[str, str]:
    return {
        "storage.access_key_id": "AKID",
        "storage.secret_access_key": "SECRET",
        "storage.endpoint": "oss-cn-beijing.example.com",
        "storage.bucket": "bkt",
        "storage.region": "cn-beijing",
    }


# ---------------------------------------------------------------------------
# LocalObjectStore
# ---------------------------------------------------------------------------


async def test_local_put_writes_file_and_returns_cache_busted_url(tmp_path):
    store = LocalObjectStore(tmp_path)
    data = b"webp-bytes"
    url = await store.put(key="avatars/u1.webp", data=data, content_type="image/webp")
    assert (tmp_path / "avatars" / "u1.webp").read_bytes() == data
    assert url == f"/api/auth/avatars/avatars/u1.webp?v={hashlib.sha256(data).hexdigest()[:8]}"


async def test_local_and_routed_support_custom_url_prefixes(tmp_path):
    data = b"img"
    digest = hashlib.sha256(data).hexdigest()[:8]
    store = RoutedObjectStore(
        StubPlatformConfig(),
        tmp_path,
        url_prefixes={"notifications": "/api/notifications/images"},
    )
    ntf_url = await store.put(key="notifications/a.webp", data=data, content_type="image/webp")
    av_url = await store.put(key="avatars/u1.webp", data=data, content_type="image/webp")
    assert ntf_url == f"/api/notifications/images/notifications/a.webp?v={digest}"
    assert av_url == f"/api/auth/avatars/avatars/u1.webp?v={digest}"


async def test_local_put_creates_parent_dirs(tmp_path):
    store = LocalObjectStore(tmp_path / "deep")
    await store.put(key="a/b/c.bin", data=b"x", content_type="application/octet-stream")
    assert (tmp_path / "deep" / "a" / "b" / "c.bin").read_bytes() == b"x"


async def test_local_url_changes_with_content(tmp_path):
    store = LocalObjectStore(tmp_path)
    url1 = await store.put(key="k", data=b"one", content_type="image/webp")
    url2 = await store.put(key="k", data=b"two", content_type="image/webp")
    assert url1 != url2


async def test_local_delete_removes_file_and_ignores_missing(tmp_path):
    store = LocalObjectStore(tmp_path)
    await store.put(key="a/b.bin", data=b"x", content_type="application/octet-stream")
    await store.delete(key="a/b.bin")
    assert not (tmp_path / "a" / "b.bin").exists()
    await store.delete(key="a/b.bin")  # 不存在：静默忽略


@pytest.mark.parametrize("key", ["..", "../secret", "a/../../secret", "/etc/passwd", "a/..", ""])
async def test_local_rejects_unsafe_keys(tmp_path, key):
    store = LocalObjectStore(tmp_path)
    with pytest.raises(ValueError, match="unsafe object key"):
        await store.put(key=key, data=b"x", content_type="application/octet-stream")
    with pytest.raises(ValueError, match="unsafe object key"):
        await store.delete(key=key)
    with pytest.raises(ValueError, match="unsafe object key"):
        store.path(key)


async def test_local_path_is_where_put_writes(tmp_path):
    store = LocalObjectStore(tmp_path)
    await store.put(key="avatars/u1.webp", data=b"x", content_type="image/webp")
    assert store.path("avatars/u1.webp").read_bytes() == b"x"


# ---------------------------------------------------------------------------
# S3 URL 规则
# ---------------------------------------------------------------------------


def test_s3_virtual_host_url_for_domain_endpoint():
    store = S3ObjectStore(
        endpoint="s3.eu-west-1.amazonaws.com",
        bucket="bkt",
        region="eu-west-1",
        access_key_id="AK",
        secret_access_key="SK",
    )
    assert store.public_url("avatars/u1.webp") == (
        "https://bkt.s3.eu-west-1.amazonaws.com/avatars/u1.webp"
    )


def test_s3_path_style_url_for_ip_endpoint():
    store = S3ObjectStore(
        endpoint="192.168.1.10:9000",
        bucket="bkt",
        region="eu-west-1",
        access_key_id="AK",
        secret_access_key="SK",
    )
    assert store.public_url("avatars/u1.webp") == "https://192.168.1.10:9000/bkt/avatars/u1.webp"


def test_s3_path_style_url_for_localhost():
    store = S3ObjectStore(
        endpoint="localhost:9000",
        bucket="bkt",
        region="r",
        access_key_id="AK",
        secret_access_key="SK",
    )
    assert store.public_url("k") == "https://localhost:9000/bkt/k"


def test_s3_explicit_scheme_is_preserved():
    store = S3ObjectStore(
        endpoint="http://192.168.1.10:9000",
        bucket="bkt",
        region="r",
        access_key_id="AK",
        secret_access_key="SK",
    )
    assert store.public_url("k") == "http://192.168.1.10:9000/bkt/k"


# ---------------------------------------------------------------------------
# S3 put/delete（respx 拦截 httpx）
# ---------------------------------------------------------------------------


async def test_s3_put_signs_and_returns_public_url():
    store = S3ObjectStore(
        endpoint="s3.eu-west-1.amazonaws.com",
        bucket="bkt",
        region="eu-west-1",
        access_key_id="AK",
        secret_access_key="SK",
    )
    data = b"avatar-bytes"
    with respx.mock:
        route = respx.put("https://bkt.s3.eu-west-1.amazonaws.com/avatars/u1.webp").mock(
            return_value=httpx.Response(200)
        )
        url = await store.put(key="avatars/u1.webp", data=data, content_type="image/webp")
    assert url == "https://bkt.s3.eu-west-1.amazonaws.com/avatars/u1.webp"
    request = route.calls[0].request
    assert request.content == data
    assert request.headers["content-type"] == "image/webp"
    assert request.headers["x-amz-content-sha256"] == hashlib.sha256(data).hexdigest()
    assert request.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AK/")


async def test_s3_put_non_2xx_raises_with_status_and_detail_excerpt():
    store = S3ObjectStore(
        endpoint="s3.eu-west-1.amazonaws.com",
        bucket="bkt",
        region="eu-west-1",
        access_key_id="AK",
        secret_access_key="SK",
    )
    with respx.mock:
        respx.put("https://bkt.s3.eu-west-1.amazonaws.com/k").mock(
            return_value=httpx.Response(403, text="<Error>AccessDenied</Error>" + "x" * 500)
        )
        with pytest.raises(ObjectStoreError) as excinfo:
            await store.put(key="k", data=b"d", content_type="image/webp")
    assert excinfo.value.status == 403
    assert excinfo.value.detail.startswith("<Error>AccessDenied</Error>")
    assert len(excinfo.value.detail) == 200


async def test_s3_delete_204_ok_and_non_2xx_raises():
    store = S3ObjectStore(
        endpoint="192.168.1.10:9000",
        bucket="bkt",
        region="eu-west-1",
        access_key_id="AK",
        secret_access_key="SK",
    )
    with respx.mock:
        respx.delete("https://192.168.1.10:9000/bkt/ok").mock(return_value=httpx.Response(204))
        respx.delete("https://192.168.1.10:9000/bkt/bad").mock(
            return_value=httpx.Response(500, text="boom")
        )
        await store.delete(key="ok")
        with pytest.raises(ObjectStoreError) as excinfo:
            await store.delete(key="bad")
    assert excinfo.value.status == 500


# ---------------------------------------------------------------------------
# SigV4 固定向量
# ---------------------------------------------------------------------------


def test_sigv4_key_derivation_matches_aws_official_vector():
    # AWS 官方文档《Examples of how to derive a signing key for Signature Version 4》：
    # secret/date 20120215/region us-east-1/service iam 的 kSigning。
    key = _derive_signing_key(
        "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "20120215", "us-east-1", "iam"
    )
    assert key.hex() == "f4780e2d9f65fa895f9c67b32ce1baf0b0d8a43505a000a1a9e090d414db404d"


def test_sigv4_put_signature_matches_fixed_vector():
    # 固定 x-amz-date=20150830T123600Z，期望值由 botocore 1.43.94 SigV4Auth 对同一
    # 请求签名交叉验证得出（S3 必须签 x-amz-content-sha256，官方 iam 向量不含该头）。
    store = S3ObjectStore(
        endpoint="s3.eu-west-1.amazonaws.com",
        bucket="bkt",
        region="eu-west-1",
        access_key_id="AKIDEXAMPLE",
        secret_access_key="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
    )
    headers = store._signed_headers(
        "PUT",
        "https://bkt.s3.eu-west-1.amazonaws.com/avatars/u1.webp",
        hashlib.sha256(b"avatar-bytes").hexdigest(),
        extra_headers={"content-type": "image/webp"},
        now=datetime(2015, 8, 30, 12, 36, 0, tzinfo=UTC),
    )
    assert headers["Authorization"] == (
        "AWS4-HMAC-SHA256 "
        "Credential=AKIDEXAMPLE/20150830/eu-west-1/s3/aws4_request, "
        "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date, "
        "Signature=65362f0c1726e53e9c9d617b842109732467ffd7e146ee24b3a55a1b7361591e"
    )


def test_sigv4_delete_path_style_signature_matches_fixed_vector():
    # path-style（host 带端口）+ 空 payload 的 DELETE；同样经 botocore 交叉验证。
    store = S3ObjectStore(
        endpoint="192.168.1.10:9000",
        bucket="bkt",
        region="eu-west-1",
        access_key_id="AKIDEXAMPLE",
        secret_access_key="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
    )
    headers = store._signed_headers(
        "DELETE",
        "https://192.168.1.10:9000/bkt/avatars/u1.webp",
        hashlib.sha256(b"").hexdigest(),
        now=datetime(2015, 8, 30, 12, 36, 0, tzinfo=UTC),
    )
    assert headers["Authorization"] == (
        "AWS4-HMAC-SHA256 "
        "Credential=AKIDEXAMPLE/20150830/eu-west-1/s3/aws4_request, "
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date, "
        "Signature=10a6018414f551ac2a0a6360cb2d64ca496cd4a3409ae0bc7f21606580a1d34b"
    )


# ---------------------------------------------------------------------------
# RoutedObjectStore
# ---------------------------------------------------------------------------


class _ExplodingS3:
    """构造即记录；任何 put/delete 调用都抛错。"""

    instances: list[_ExplodingS3] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        _ExplodingS3.instances.append(self)

    async def put(self, *, key: str, data: bytes, content_type: str) -> str:
        raise ObjectStoreError("remote down", status=503, detail="unavailable")

    async def delete(self, *, key: str) -> None:
        raise ObjectStoreError("remote down", status=503, detail="unavailable")


@pytest.fixture(autouse=True)
def _reset_exploding_instances():
    _ExplodingS3.instances.clear()


async def test_router_uses_local_when_any_gate_key_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(router_module, "S3ObjectStore", _ExplodingS3)
    values = _remote_values()
    values["storage.bucket"] = ""  # 五门缺一 → 本地
    store = RoutedObjectStore(StubPlatformConfig(values), tmp_path)
    url = await store.put(key="avatars/u1.webp", data=b"d", content_type="image/webp")
    assert url.startswith("/api/auth/avatars/")
    assert (tmp_path / "avatars" / "u1.webp").read_bytes() == b"d"
    assert _ExplodingS3.instances == []  # 根本没尝试远程


async def test_router_default_config_is_all_local(tmp_path, monkeypatch):
    monkeypatch.setattr(router_module, "S3ObjectStore", _ExplodingS3)
    store = RoutedObjectStore(StubPlatformConfig(), tmp_path)
    await store.put(key="a", data=b"x", content_type="image/webp")
    await store.delete(key="a")
    assert _ExplodingS3.instances == []


async def test_router_remote_failure_falls_back_to_local(tmp_path, monkeypatch):
    monkeypatch.setattr(router_module, "S3ObjectStore", _ExplodingS3)
    store = RoutedObjectStore(StubPlatformConfig(_remote_values()), tmp_path)
    url = await store.put(key="avatars/u1.webp", data=b"d", content_type="image/webp")
    assert url.startswith("/api/auth/avatars/")
    assert (tmp_path / "avatars" / "u1.webp").read_bytes() == b"d"
    assert len(_ExplodingS3.instances) == 1  # 确实先尝试了远程


async def test_router_remote_success_returns_remote_url(tmp_path, monkeypatch):
    class _OkS3:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        async def put(self, *, key: str, data: bytes, content_type: str) -> str:
            return f"https://bkt.oss-cn-beijing.example.com/{key}"

        async def delete(self, *, key: str) -> None:
            raise AssertionError("not called here")

    monkeypatch.setattr(router_module, "S3ObjectStore", _OkS3)
    store = RoutedObjectStore(StubPlatformConfig(_remote_values()), tmp_path)
    url = await store.put(key="avatars/u1.webp", data=b"d", content_type="image/webp")
    assert url == "https://bkt.oss-cn-beijing.example.com/avatars/u1.webp"
    assert not (tmp_path / "avatars" / "u1.webp").exists()  # 远程成功不写本地


async def test_router_delete_remote_failure_only_warns(tmp_path, monkeypatch):
    monkeypatch.setattr(router_module, "S3ObjectStore", _ExplodingS3)
    store = RoutedObjectStore(StubPlatformConfig(_remote_values()), tmp_path)
    await store.delete(key="avatars/u1.webp")  # 不抛、不降级（本地本来就没有）


async def test_router_delete_local_when_gate_incomplete(tmp_path, monkeypatch):
    monkeypatch.setattr(router_module, "S3ObjectStore", _ExplodingS3)
    store = RoutedObjectStore(StubPlatformConfig(), tmp_path)
    await store.put(key="a", data=b"x", content_type="image/webp")
    await store.delete(key="a")
    assert not (tmp_path / "a").exists()


async def test_router_passes_five_keys_to_s3(tmp_path, monkeypatch):
    captured: dict[str, Any] = {}

    class _CaptureS3:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

        async def put(self, *, key: str, data: bytes, content_type: str) -> str:
            return "https://x/y"

        async def delete(self, *, key: str) -> None:
            return None

    monkeypatch.setattr(router_module, "S3ObjectStore", _CaptureS3)
    store = RoutedObjectStore(StubPlatformConfig(_remote_values()), tmp_path)
    await store.put(key="k", data=b"d", content_type="image/webp")
    assert captured == {
        "endpoint": "oss-cn-beijing.example.com",
        "bucket": "bkt",
        "region": "cn-beijing",
        "access_key_id": "AKID",
        "secret_access_key": "SECRET",
    }
