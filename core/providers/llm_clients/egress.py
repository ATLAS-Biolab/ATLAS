"""Local HTTP proxy for official foreign model hosts.

The proxy URL comes from ``llm.egress_proxy``. It is applied only when the
request host is an exact member of the official set. Custom endpoints keep the
pinned-IP transport and never receive this proxy.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

OFFICIAL_EGRESS_HOSTS = frozenset(
    {
        "api.openai.com",
        "api.anthropic.com",
        "generativelanguage.googleapis.com",
        "aiplatform.googleapis.com",
        "oauth2.googleapis.com",
    }
)


def egress_proxy_for(url: str, configured: str) -> str | None:
    """Return ``configured`` only for an exact official hostname."""
    if not configured:
        return None
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host in OFFICIAL_EGRESS_HOSTS:
        return configured
    return None


def http_client_kwargs(
    *,
    timeout: Any,
    base_url: str,
    egress_proxy: str,
    trust_env: bool,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "timeout": timeout,
        "trust_env": trust_env,
        "follow_redirects": False,
    }
    proxy = egress_proxy_for(base_url, egress_proxy)
    if proxy:
        kwargs["proxy"] = proxy
    return kwargs
