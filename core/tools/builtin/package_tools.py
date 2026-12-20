"""Tools for inspecting the preinstalled runtime Python package catalog."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput
from core.tools.runtime_packages import list_runtime_packages, load_runtime_package_catalog


class PackageListTool:
    name = "package_list"
    description = (
        "List preinstalled sandbox packages (Python, R/Bioconductor, and scientific/doc CLIs)."
    )
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=30.0,
    )

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "group": {
                    "type": "string",
                    "enum": ["A", "B", "C", "D", "F", "G"],
                    "description": (
                        "A=chem, B=mol/plot, C=bio/R, D=DB/HTTP, F=files/docs, G=stats/ML"
                    ),
                },
                "query": {
                    "type": "string",
                    "description": "Name or purpose substring",
                },
            },
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        del ctx
        group = parameters.get("group")
        query = parameters.get("query")
        catalog = load_runtime_package_catalog()
        packages = list_runtime_packages(
            group=str(group) if group else None,
            query=str(query) if query else None,
        )
        payload = {
            "policy": catalog.policy,
            "groups": catalog.groups,
            "count": len(packages),
            "packages": [
                {
                    "name": p.name,
                    "pip": p.pip,
                    "group": p.group,
                    "purpose": p.purpose,
                    "install": p.install,
                }
                for p in packages
            ],
        }
        summary = f"{len(packages)} preinstalled package(s)"
        if group:
            summary += f" in group {str(group).upper()}"
        if query:
            summary += f" matching {query!r}"
        yield ToolOutput(
            summary=summary,
            details=json.dumps(payload, indent=2, ensure_ascii=False),
            details_format="json",
            is_error=False,
            extra_data={"package_list": payload},
        )
