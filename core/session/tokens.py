"""Token estimation for context budgeting — delegates to the shared counter."""

from __future__ import annotations

from core.providers.tokens import count_text


class TokenService:
    """Thin wrapper over the process-wide TokenCounter."""

    def estimate_text(self, text: str) -> int:
        return count_text(text)

    def estimate_messages(self, messages: list[str]) -> int:
        return sum(self.estimate_text(item) for item in messages)
