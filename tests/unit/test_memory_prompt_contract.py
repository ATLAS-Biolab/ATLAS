"""Contract tests for the shared personal-memory policy and tool schema SSOT."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from core.config.loader import DEFAULT_CONFIG_PATH, load_settings
from core.config.models import DreamConfig
from core.dream.agent_loop import DreamFinishTool
from core.dream.consolidator import _DREAM_SYSTEM_PROMPT, DreamConsolidator, _IncrementalDigest
from core.memory.models import (
    MEMORY_CATEGORY_DESCRIPTION,
    MEMORY_CONTENT_DESCRIPTION,
    MemoryDocument,
    render_memory,
)
from core.orchestration.personal_memory import render_memory_snapshot
from core.prompts import (
    ASSISTANT_SYSTEM_PROMPT,
    MAIN_SYSTEM_PROMPT,
    PromptCapabilities,
    PromptSpec,
    compile_system_prompt,
)
from core.prompts.shared_rules import PERSONAL_MEMORY_POLICY
from core.tools.builtin.memory_tools import MemoryRememberTool


def test_all_memory_writing_surfaces_share_policy_ssot() -> None:
    assert PERSONAL_MEMORY_POLICY in MAIN_SYSTEM_PROMPT
    assert PERSONAL_MEMORY_POLICY in ASSISTANT_SYSTEM_PROMPT
    assert PERSONAL_MEMORY_POLICY in _DREAM_SYSTEM_PROMPT
    assert "expected >85%" in _DREAM_SYSTEM_PROMPT
    assert "loop_ops" in _DREAM_SYSTEM_PROMPT


def test_policy_omitted_when_memory_disabled_or_read_only() -> None:
    full = PromptCapabilities.full_default()
    for caps in (replace(full, memory_enabled=False), replace(full, memory_writable=False)):
        main_text = compile_system_prompt(PromptSpec.main(), caps).render()
        asst_text = compile_system_prompt(PromptSpec.assistant(), caps).render()
        assert PERSONAL_MEMORY_POLICY not in main_text
        assert PERSONAL_MEMORY_POLICY not in asst_text


def test_memory_and_dream_tools_share_schema_descriptions() -> None:
    mem_props = MemoryRememberTool().get_schema()["properties"]
    dream_props = DreamFinishTool().get_schema()["properties"]["memory_ops"]["items"]["properties"]

    assert mem_props["category"]["description"] == MEMORY_CATEGORY_DESCRIPTION
    assert dream_props["category"]["description"] == MEMORY_CATEGORY_DESCRIPTION
    assert mem_props["content"]["description"] == MEMORY_CONTENT_DESCRIPTION
    assert dream_props["content"]["description"] == MEMORY_CONTENT_DESCRIPTION
    assert "long-term goals" not in MEMORY_CATEGORY_DESCRIPTION


def test_snapshot_preamble_prioritizes_live_environment_state() -> None:
    doc = MemoryDocument(
        profile="Prefers concise replies.",
        notes="",
        revision="abc123",
        tokens=10,
        max_tokens=2500,
    )
    rendered = render_memory_snapshot(doc)
    assert "live workspace/tool state" in rendered
    assert "Prefers concise replies." in rendered


def test_dream_defaults_and_plain_memory_header(monkeypatch) -> None:
    cfg = DreamConfig()
    assert cfg.min_new_project_turns == 3
    assert cfg.max_memory_adds_per_run == 1

    monkeypatch.setenv("ATLAS_LOAD_DOTENV", "0")
    yaml_cfg = load_settings(config_path=DEFAULT_CONFIG_PATH).dream
    assert yaml_cfg.min_new_project_turns == 3
    assert yaml_cfg.max_memory_adds_per_run == 1

    now = datetime(2026, 12, 18, 4, 0, tzinfo=UTC)
    digest = _IncrementalDigest(
        assistant_session_id="",
        assistant_compaction_summary=None,
        assistant_turns=[],
        changed_projects=[],
        total_new_project_turns=0,
        next_assistant_cursor=-1,
        next_project_cursors={},
    )
    prompt = DreamConsolidator._build_user_prompt(  # noqa: SLF001
        None,  # type: ignore[arg-type]
        render_memory("Prefers concise replies.", ""),
        [],
        digest,
        now=now,
        since=now,
    )
    assert "=== Current Personal Memory ===\n" in prompt
