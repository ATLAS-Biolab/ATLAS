"""Session-scoped invoked-skill tracker (Phase 4).

Records successful ``skill_get`` and full ``@`` mention loads. After
compaction, a short restore block is appended so the model still knows
which skill_ids were used — it must call ``skill_get`` again if it needs
the bodies. Never forges tool_call / tool_result pairs.
"""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from core.messages.models import SKILL_RESTORE_META, MessageType, UnifiedMessage
from core.prompts.directives import wrap_system_reminder
from core.skills.ids import is_valid_skill_id

InvokeSource = Literal["get", "mention"]

RESTORE_HEADING = "[Invoked skills]"
_MAX_INVOKED = 32
_SKILL_SYSTEM_RE = re.compile(r"\[skill:([a-z0-9_-]+)\]")
_SKILL_ID_TAG_RE = re.compile(r"<id>([a-z0-9_-]+)</id>")


@dataclass(frozen=True)
class InvokedSkill:
    """One skill loaded in this session (L2 get or full @ mention)."""

    skill_id: str
    source: InvokeSource
    version: str = ""

    def to_dict(self) -> dict[str, str]:
        payload = {"skill_id": self.skill_id, "source": self.source}
        if self.version:
            payload["version"] = self.version
        return payload


class SkillSessionTracker:
    """In-memory invoked list, keyed by session_id.

    QuerySession is often rebuilt on reconnect; call
    :meth:`hydrate_if_absent` from persisted history so a later compact
    can still emit a restore block.
    """

    def __init__(self) -> None:
        self._by_session: dict[str, OrderedDict[str, InvokedSkill]] = {}

    def record(
        self,
        session_id: str,
        skill_id: str,
        *,
        source: InvokeSource,
        version: str = "",
    ) -> InvokedSkill | None:
        sid = str(skill_id or "").strip()
        if not session_id or not is_valid_skill_id(sid):
            return None
        bucket = self._by_session.setdefault(session_id, OrderedDict())
        if sid in bucket:
            del bucket[sid]
        item = InvokedSkill(skill_id=sid, source=source, version=str(version or "").strip())
        bucket[sid] = item
        while len(bucket) > _MAX_INVOKED:
            bucket.popitem(last=False)
        return item

    def list_invoked(self, session_id: str) -> list[InvokedSkill]:
        return list(self._by_session.get(session_id, {}).values())

    def known(self, session_id: str) -> bool:
        return session_id in self._by_session

    def forget(self, session_id: str) -> None:
        """Drop the in-memory list so the next hydrate reads filtered history."""
        self._by_session.pop(session_id, None)

    def hydrate_if_absent(self, session_id: str, items: Iterable[InvokedSkill]) -> None:
        if session_id in self._by_session:
            return
        bucket: OrderedDict[str, InvokedSkill] = OrderedDict()
        for item in items:
            if not is_valid_skill_id(item.skill_id):
                continue
            if item.skill_id in bucket:
                del bucket[item.skill_id]
            bucket[item.skill_id] = item
        self._by_session[session_id] = bucket


def invoked_from_skill_mention(
    inject_system: str | None,
    inject_user: str | None,
    *,
    version: str = "",
) -> InvokedSkill | None:
    """Full ``@`` inject only — metadata mode does not count as invoked."""
    if not inject_user or "<skill>" not in inject_user:
        return None
    match = _SKILL_SYSTEM_RE.search(inject_system or "")
    skill_id = match.group(1) if match else ""
    if not skill_id:
        tagged = _SKILL_ID_TAG_RE.search(inject_user)
        skill_id = tagged.group(1) if tagged else ""
    if not is_valid_skill_id(skill_id):
        return None
    return InvokedSkill(skill_id=skill_id, source="mention", version=version)


def format_invoked_skills_restore(invoked: Iterable[InvokedSkill]) -> str:
    items = [item for item in invoked if is_valid_skill_id(item.skill_id)]
    if not items:
        return ""
    lines = [
        RESTORE_HEADING,
        "These skills were loaded earlier in this session. "
        "Their full instructions may have been removed by context compaction.",
        "If you still need their procedures, call skill_get again with the same "
        "skill_id — do not assume you still remember the SKILL.md bodies.",
        "",
    ]
    for item in items:
        extra: list[str] = []
        if item.version:
            extra.append(f"v{item.version}")
        extra.append(f"source={item.source}")
        lines.append(f"- `{item.skill_id}` ({', '.join(extra)})")
    return wrap_system_reminder("\n".join(lines))


def reconstruct_invoked(messages: Iterable[UnifiedMessage]) -> list[InvokedSkill]:
    """Rebuild the invoked list from persisted history (reconnect / new QuerySession)."""
    by_id: OrderedDict[str, InvokedSkill] = OrderedDict()
    for message in messages:
        if _is_restore_message(message):
            for item in _invoked_from_restore_meta(message):
                _put(by_id, item)
            continue
        parsed = _invoked_from_tool_result(message)
        if parsed is not None:
            _put(by_id, parsed)
            continue
        if message.message_type == MessageType.USER_INPUT:
            for skill_id in _skill_ids_from_mention_markup(message.content or ""):
                _put(by_id, InvokedSkill(skill_id=skill_id, source="mention"))
    return list(by_id.values())


def _put(bucket: OrderedDict[str, InvokedSkill], item: InvokedSkill) -> None:
    if item.skill_id in bucket:
        del bucket[item.skill_id]
    bucket[item.skill_id] = item


def _is_restore_message(message: UnifiedMessage) -> bool:
    meta = message.metadata or {}
    return bool(meta.get(SKILL_RESTORE_META))


def _invoked_from_restore_meta(message: UnifiedMessage) -> list[InvokedSkill]:
    raw = (message.metadata or {}).get("invoked")
    if not isinstance(raw, list):
        return []
    out: list[InvokedSkill] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        skill_id = str(item.get("skill_id") or "").strip()
        source = str(item.get("source") or "get").strip()
        if source not in {"get", "mention"}:
            source = "get"
        version = str(item.get("version") or "").strip()
        if is_valid_skill_id(skill_id):
            out.append(InvokedSkill(skill_id=skill_id, source=source, version=version))
    return out


def _invoked_from_tool_result(message: UnifiedMessage) -> InvokedSkill | None:
    if message.message_type != MessageType.TOOL_RESULT:
        return None
    if message.tool_name != "skill_get" or message.is_error:
        return None
    skill_id, version = _skill_id_from_tool_message(message)
    if not is_valid_skill_id(skill_id):
        return None
    return InvokedSkill(skill_id=skill_id, source="get", version=version)


def _skill_id_from_tool_message(message: UnifiedMessage) -> tuple[str, str]:
    skill_id = ""
    version = ""
    parsed = _json_object(message.tool_params)
    if parsed:
        skill_id = str(parsed.get("skill_id") or "").strip()
    data = (message.metadata or {}).get("data")
    if isinstance(data, dict):
        skill_id = skill_id or str(data.get("skill_id") or "").strip()
        version = str(data.get("skill_version") or "").strip()
        nested = data.get("tool_params")
        if not skill_id and isinstance(nested, dict):
            skill_id = str(nested.get("skill_id") or "").strip()
    payload = _json_object(message.content)
    if payload:
        skill_id = skill_id or str(payload.get("skill_id") or "").strip()
        version = version or str(payload.get("version") or "").strip()
    return skill_id, version


def _skill_ids_from_mention_markup(content: str) -> list[str]:
    if "<skill>" not in content:
        return []
    return [
        match.group(1)
        for match in _SKILL_ID_TAG_RE.finditer(content)
        if is_valid_skill_id(match.group(1))
    ]


def _json_object(raw: str | None) -> dict | None:
    text = str(raw or "").strip()
    if not text.startswith("{"):
        return None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None
