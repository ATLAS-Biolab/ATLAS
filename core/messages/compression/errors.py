"""Compression errors."""


class ContextOverBudgetError(RuntimeError):
    """Raised when context cannot fit budget even after compression."""
