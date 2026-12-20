"""Route modules."""

from apps.web_api.routes import (
    admin_models,
    agents,
    artifacts,
    auth,
    catalog,
    filesystem,
    hpc_jobs,
    llm,
    resources,
    sessions,
    system,
    todos,
)

__all__ = [
    "admin_models",
    "agents",
    "artifacts",
    "auth",
    "catalog",
    "filesystem",
    "hpc_jobs",
    "llm",
    "resources",
    "sessions",
    "system",
    "todos",
]
