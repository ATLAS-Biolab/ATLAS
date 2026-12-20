"""Project creation shared by REST and the assistant's project_create."""

from __future__ import annotations

from core.projects.models import Project
from core.projects.repository import ProjectRepository

PROJECT_NAME_MAX_CHARS = 20


class ProjectCreateError(ValueError):
    pass


def validate_project_name(name: str) -> str:
    clean = name.strip()
    if not clean or len(clean) > PROJECT_NAME_MAX_CHARS:
        raise ProjectCreateError(f"project name must be 1-{PROJECT_NAME_MAX_CHARS} characters")
    return clean


async def create_project(
    projects: ProjectRepository, *, owner_id: str, name: str, description: str = ""
) -> Project:
    clean = validate_project_name(name)
    summary = description.strip()
    return await projects.create_with_owner(
        name=clean,
        owner_id=owner_id,
        settings={"description": summary} if summary else None,
    )
