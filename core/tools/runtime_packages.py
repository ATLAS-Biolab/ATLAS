"""Load the runtime Python package catalog (config/runtime-python-packages.yaml)."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from core.llm.bootstrap import project_root


@dataclass(frozen=True)
class RuntimePackage:
    name: str
    pip: str
    group: str
    purpose: str
    # science → atlas-sandbox via pyproject extra;
    # sandbox_conda / sandbox_pip / sandbox_apt / sandbox_source / sandbox_r → sandbox Dockerfile only
    install: str = "science"
    # Portal「软件工具」卡片。purpose 仍给 Agent；summary 是给人看的介绍。
    display_name: str = ""
    summary: str = ""
    doc_url: str = ""
    category: str = ""


@dataclass(frozen=True)
class RuntimePackageCatalog:
    version: int
    policy: dict[str, Any]
    groups: dict[str, str]
    categories: dict[str, str]
    packages: tuple[RuntimePackage, ...]


def _package_from_raw(item: dict[str, Any], presentation: dict[str, Any]) -> RuntimePackage:
    name = str(item["name"])
    return RuntimePackage(
        name=name,
        pip=str(item["pip"]),
        group=str(item["group"]),
        purpose=str(item.get("purpose") or ""),
        install=str(item.get("install") or "science"),
        display_name=str(presentation.get("display_name") or name),
        summary=str(presentation.get("summary") or "").strip(),
        doc_url=str(presentation.get("doc_url") or "").strip(),
        category=str(presentation.get("category") or "").strip(),
    )


def catalog_path() -> Path:
    return project_root() / "config" / "runtime-python-packages.yaml"


@lru_cache(maxsize=1)
def load_runtime_package_catalog() -> RuntimePackageCatalog:
    path = catalog_path()
    if not path.is_file():
        raise FileNotFoundError(f"runtime package catalog missing: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    presentations = raw.get("presentations") or {}
    packages = tuple(
        _package_from_raw(item, presentations.get(str(item["name"])) or {})
        for item in raw.get("packages") or []
    )
    groups_raw = raw.get("groups") or {}
    groups = {str(key): str((value or {}).get("title") or key) for key, value in groups_raw.items()}
    categories = {
        str(key): str(value["title"]) for key, value in (raw.get("categories") or {}).items()
    }
    names = [package.name for package in packages]
    if len(names) != len(set(names)):
        raise ValueError("runtime package catalog contains duplicate package names")
    for package in packages:
        if package.category not in categories:
            raise ValueError(
                f"runtime package {package.name}: unknown category {package.category!r}"
            )
    return RuntimePackageCatalog(
        version=int(raw.get("version") or 1),
        policy=dict(raw.get("policy") or {}),
        groups=groups,
        categories=categories,
        packages=packages,
    )


def list_runtime_packages(
    *,
    group: str | None = None,
    query: str | None = None,
) -> list[RuntimePackage]:
    catalog = load_runtime_package_catalog()
    items = list(catalog.packages)
    if group:
        g = group.strip().upper()
        items = [p for p in items if p.group.upper() == g]
    if query:
        q = query.strip().lower()
        items = [
            p for p in items if q in p.name.lower() or q in p.purpose.lower() or q in p.pip.lower()
        ]
    return items


def catalog_pip_specs() -> list[str]:
    return [p.pip for p in load_runtime_package_catalog().packages if p.install == "science"]


def clear_runtime_package_cache() -> None:
    load_runtime_package_catalog.cache_clear()
