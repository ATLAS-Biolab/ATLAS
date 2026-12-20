"""LLM wire protocol clients and shared cross-provider compatibility adapters.

Four wire protocols (matching ``core.llm.catalog.LlmProviderKind``):
- ``openai_compat.py``: OpenAI Chat Completions (DeepSeek, Kimi, Qwen, Doubao,
  MiMo, Tencent, custom OpenAI-compatible relays).
- ``openai_responses.py``: OpenAI Responses API (OpenAI GPT, Vertex GPT).
- ``anthropic.py``: Anthropic Messages API (Anthropic Direct, Vertex Claude).
- ``google.py``: Google Native API (Google AI Studio, Vertex Gemini).

Shared cross-provider compatibility adapters:
- ``tool_schema.py``: Tool JSON Schema sanitization (Gemini / OpenAI / Anthropic).
- ``tool_ids.py``: Deterministic cross-provider ``tool_call_id`` normalization.
- ``google_compat.py``: Google/Gemini OpenAI-compat dialect rules for relays.
- ``openai_compat_stream.py``: Streaming tool-call accumulator & thought-tag splitter.
- ``http_transport.py``: Persistent ``httpx.AsyncClient`` transport & SSE/JSON runner.
- ``http_errors.py``: Unified HTTP + SSE error normalization.
"""

from core.providers.llm_clients.http_transport import LlmHttpTransport
from core.providers.llm_clients.pool import LlmClientPool

__all__ = ["LlmClientPool", "LlmHttpTransport"]
