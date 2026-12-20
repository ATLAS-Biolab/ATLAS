"""S3-compatible object store — httpx + hand-rolled SigV4 (R2/R3：无 boto3/oss2）。

URL 形态：
- endpoint 为 IP/localhost → path-style ``{scheme}://{endpoint}/{bucket}/{key}``
- 否则 → virtual-host style ``{scheme}://{bucket}.{endpoint}/{key}``

SigV4 签名：service="s3"，payload hash 恒为实际 body 的 sha256（DELETE 为空体
hash）。签名实现按 canonical request → string to sign → HMAC 链拆分，测试用
AWS 官方文档的固定向量（固定 x-amz-date）断言最终 signature。
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
from datetime import UTC, datetime
from urllib.parse import SplitResult, quote, urlsplit

import httpx

from core.providers.object_store import ObjectStoreError

_REQUEST_TIMEOUT_SECONDS = 30.0
_SERVICE = "s3"
_EMPTY_PAYLOAD_SHA256 = hashlib.sha256(b"").hexdigest()


class S3ObjectStore:
    """``ObjectStorePort`` over an S3-compatible HTTP API (PUT/DELETE only)."""

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        region: str,
        access_key_id: str,
        secret_access_key: str,
    ) -> None:
        endpoint = endpoint.strip()
        if not endpoint:
            raise ValueError("endpoint must not be empty")
        scheme, sep, host = endpoint.partition("://")
        if not sep:
            scheme, host = "https", scheme
        self._scheme = scheme
        self._host = host.rstrip("/")
        self._bucket = bucket
        self._region = region
        self._access_key_id = access_key_id
        self._secret_access_key = secret_access_key
        self._path_style = _is_ip_or_localhost(self._host)

    def public_url(self, key: str) -> str:
        """公网 URL：与请求 URL 同形（endpoint 无 scheme 时即为 https）。"""
        return self._object_url(key)

    async def put(self, *, key: str, data: bytes, content_type: str) -> str:
        url = self._object_url(key)
        payload_hash = hashlib.sha256(data).hexdigest()
        headers = self._signed_headers(
            "PUT", url, payload_hash, extra_headers={"content-type": content_type}
        )
        # trust_env=False：对象存储流量直连，不受 shell http(s)_proxy 影响
        async with httpx.AsyncClient(timeout=_REQUEST_TIMEOUT_SECONDS, trust_env=False) as client:
            response = await client.put(url, content=data, headers=headers)
        if not 200 <= response.status_code < 300:
            raise ObjectStoreError(
                f"s3 put failed with status {response.status_code}",
                status=response.status_code,
                detail=response.text[:200],
            )
        return self.public_url(key)

    async def delete(self, *, key: str) -> None:
        url = self._object_url(key)
        headers = self._signed_headers("DELETE", url, _EMPTY_PAYLOAD_SHA256)
        async with httpx.AsyncClient(timeout=_REQUEST_TIMEOUT_SECONDS, trust_env=False) as client:
            response = await client.delete(url, headers=headers)
        if not 200 <= response.status_code < 300:
            raise ObjectStoreError(
                f"s3 delete failed with status {response.status_code}",
                status=response.status_code,
                detail=response.text[:200],
            )

    async def test_connection(self) -> None:
        """Issue a signed HEAD request against the bucket root without writing or deleting."""
        url = self._bucket_url()
        headers = self._signed_headers("HEAD", url, _EMPTY_PAYLOAD_SHA256)
        async with httpx.AsyncClient(timeout=_REQUEST_TIMEOUT_SECONDS, trust_env=False) as client:
            response = await client.head(url, headers=headers)
        if not 200 <= response.status_code < 300:
            raise ObjectStoreError(
                f"s3 head failed with status {response.status_code}",
                status=response.status_code,
                detail="",
            )

    def _bucket_url(self) -> str:
        if self._path_style:
            return f"{self._scheme}://{self._host}/{self._bucket}/"
        return f"{self._scheme}://{self._bucket}.{self._host}/"

    def _object_url(self, key: str) -> str:
        path = quote(key, safe="/")
        if self._path_style:
            return f"{self._scheme}://{self._host}/{self._bucket}/{path}"
        return f"{self._scheme}://{self._bucket}.{self._host}/{path}"

    def _signed_headers(
        self,
        method: str,
        url: str,
        payload_hash: str,
        *,
        extra_headers: dict[str, str] | None = None,
        now: datetime | None = None,
    ) -> dict[str, str]:
        """SigV4 签名头。``now`` 可注入固定值以复现官方测试向量。"""
        now = now or datetime.now(UTC)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        parsed = urlsplit(url)
        signed: dict[str, str] = {
            "host": parsed.netloc,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if extra_headers:
            signed.update(extra_headers)
        canonical_request = _canonical_request(method, parsed, signed, payload_hash)
        credential_scope = f"{date_stamp}/{self._region}/{_SERVICE}/aws4_request"
        string_to_sign = "\n".join(
            (
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            )
        )
        signing_key = _derive_signing_key(
            self._secret_access_key, date_stamp, self._region, _SERVICE
        )
        signature = hmac.new(
            signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return {
            **signed,
            "Authorization": (
                f"AWS4-HMAC-SHA256 Credential={self._access_key_id}/{credential_scope}, "
                f"SignedHeaders={';'.join(sorted(signed))}, "
                f"Signature={signature}"
            ),
        }


def _canonical_request(
    method: str, parsed: SplitResult, headers: dict[str, str], payload_hash: str
) -> str:
    """Canonical request（SigV4 task 1）。

    本实现从不签发 query 参数，canonical query 直接透传 URL 原样（恒为空串或
    调用方显式给出的已排序参数）。
    """
    names = sorted(headers)
    canonical_headers = "".join(f"{name}:{headers[name].strip()}\n" for name in names)
    return "\n".join(
        (
            method,
            parsed.path or "/",
            parsed.query,
            canonical_headers,
            ";".join(names),
            payload_hash,
        )
    )


def _derive_signing_key(secret: str, date_stamp: str, region: str, service: str) -> bytes:
    """SigV4 HMAC 链：AWS4+secret → date → region → service → aws4_request。"""

    def _sign(key: bytes, message: str) -> bytes:
        return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()

    k_date = _sign(("AWS4" + secret).encode("utf-8"), date_stamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    return _sign(k_service, "aws4_request")


def _is_ip_or_localhost(host: str) -> bool:
    """host 为去 scheme 的 ``hostname[:port]``；IP/localhost → path-style。"""
    name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    if name.lower() == "localhost":
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True
