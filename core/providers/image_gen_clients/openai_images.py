"""OpenAI-compatible ``POST /images/generations`` (Ark Seedream, OpenAI images)."""

from __future__ import annotations

import base64
from typing import Any

import httpx

from core.llm.credentials import ProviderCredentials
from core.llm.errors import LlmApiError
from core.providers.image_gen import ImageGenError, ImageGenRequest, ImageGenResult
from core.providers.llm_clients.http_errors import raise_for_status

_PROVIDER_LABEL = "OpenAI-compatible images"
_TIMEOUT = httpx.Timeout(120.0, connect=15.0)


class OpenAiImagesClient:
    # Ark ``images/generations`` has no mask field. Catalog load refuses mask encodings.
    supports_region_mask = False

    def __init__(self, *, credentials: ProviderCredentials, default_base_url: str) -> None:
        self._credentials = credentials
        base = credentials.base_url or default_base_url
        self._base_url = base.rstrip("/")

    async def generate(self, request: ImageGenRequest) -> ImageGenResult:
        if request.mask is not None:
            raise ImageGenError("This image API does not accept a mask.")
        body = _request_body(request)
        headers = {
            "Authorization": f"Bearer {self._credentials.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self._base_url}/images/generations"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                response = await client.post(url, json=body, headers=headers)
                raise_for_status(response, provider_label=_PROVIDER_LABEL)
                payload = response.json()
                encoded, remote = _extract_image_payload(payload)
                if encoded:
                    data = base64.b64decode(encoded)
                elif remote:
                    data = await _download_image(client, remote, headers)
                else:
                    raise ImageGenError("image API returned no image data", code="image_gen_empty")
        except ImageGenError:
            raise
        except LlmApiError as exc:
            raise ImageGenError(str(exc), code="image_gen_failed") from exc
        except httpx.HTTPError as exc:
            raise ImageGenError(f"{_PROVIDER_LABEL} transport error: {exc}") from exc
        mime = _mime_for(request.output_format)
        return ImageGenResult(data=data, mime_type=mime, model_id=request.model_id)


def _request_body(request: ImageGenRequest) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": request.model_id,
        "prompt": request.prompt,
        "watermark": bool(request.watermark),
        "response_format": "b64_json",
    }
    if request.size:
        body["size"] = request.size
    if request.output_format:
        body["output_format"] = request.output_format
    images = [_data_uri(mime, data) for mime, data in request.reference_images]
    if len(images) == 1:
        body["image"] = images[0]
    elif images:
        body["image"] = images
    return body


def _data_uri(mime: str, data: bytes) -> str:
    subtype = mime.split("/", 1)[-1].lower()
    if subtype in {"jpg", "jpeg"}:
        subtype = "jpeg"
    elif subtype not in {"png", "webp", "gif", "bmp"}:
        subtype = "png"
    return f"data:image/{subtype};base64,{base64.b64encode(data).decode('ascii')}"


def _extract_image_payload(payload: Any) -> tuple[str | None, str | None]:
    if not isinstance(payload, dict):
        return None, None
    items = payload.get("data")
    if not isinstance(items, list) or not items:
        return None, None
    first = items[0]
    if not isinstance(first, dict):
        return None, None
    encoded = first.get("b64_json")
    remote = first.get("url")
    return (
        str(encoded) if isinstance(encoded, str) and encoded.strip() else None,
        str(remote) if isinstance(remote, str) and remote.strip() else None,
    )


async def _download_image(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
) -> bytes:
    response = await client.get(url, headers={"Authorization": headers["Authorization"]})
    raise_for_status(response, provider_label=_PROVIDER_LABEL)
    data = response.content
    if not data:
        raise ImageGenError("image URL returned empty body", code="image_gen_empty")
    return data


def _mime_for(output_format: str | None) -> str:
    if (output_format or "").lower() in {"jpg", "jpeg"}:
        return "image/jpeg"
    return "image/png"
