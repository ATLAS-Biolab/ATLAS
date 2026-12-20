"""Pure-function hard guardrails for Dream memory hygiene and emergent insights."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from core.config.models import DreamConfig
from core.dream.models import DreamInsightProposal, DreamMemoryOp, DreamState
from core.memory.models import MemoryDocument

_MAX_MEMORY_ENTRY_CHARS = 240

# 绝对禁记：平台/工具/沙箱/模型故障、临时报错、凭据、相对时间词。
_PLATFORM_BUG_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(traceback|http\s*[45]\d\d|status\s*code\s*[45]\d\d|exit\s*code\s*[1-9]\d*|"
        r"tool\s+(?:failed|crashed|error)|429|500|502|503|504|"
        r"rate\s*limit|timed?\s*out|timeout|sandbox\s+error|module\s*not\s*found|"
        r"import\s*error|permission\s*denied|session_busy|websocket|bug|stack\s*trace)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(平台\s*bug|系统\s*bug|平台超时|工具报错|工具故障|工具失败|调用失败|沙箱报错|"
        r"沙箱异常|缺包|网络抖动|接口超时|请求超时|模型报错|限流|服务异常|权限报错|"
        r"页面错位|前端\s*bug)"
    ),
)

_RELATIVE_TIME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(yesterday|today|tomorrow|last\s+week|this\s+week|next\s+week|"
        r"last\s+month|recently|just\s+now|a\s+moment\s+ago)\b",
        re.IGNORECASE,
    ),
    re.compile(r"(昨天|前天|今天|明天|上周|本周|下周|上个月|刚才|刚刚|前两天)"),
)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(sk-[A-Za-z0-9_-]{12,}|api[_-]?key\s*[:=]|password\s*[:=])", re.IGNORECASE),
    re.compile(r"(密码\s*[：:=]|密钥\s*[：:=])"),
)

_SESSION_ID_RE = re.compile(r"^web_[0-9a-f]{12}$")
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def is_forbidden_memory_text(text: str) -> str | None:
    """Return a short rejection code if ``text`` violates the memory blacklist."""
    clean = text.strip()
    if not clean:
        return "empty"
    if len(clean) > _MAX_MEMORY_ENTRY_CHARS:
        return "too_long"
    if any(line.lstrip().startswith("#") for line in clean.splitlines()):
        return "heading_forbidden"
    for pattern in _SECRET_PATTERNS:
        if pattern.search(clean):
            return "secret_forbidden"
    for pattern in _PLATFORM_BUG_PATTERNS:
        if pattern.search(clean):
            return "platform_bug_forbidden"
    for pattern in _RELATIVE_TIME_PATTERNS:
        if pattern.search(clean):
            return "relative_time_forbidden"
    return None


def filter_memory_ops(
    ops: Sequence[DreamMemoryOp],
    current: MemoryDocument,
    config: DreamConfig,
) -> tuple[list[DreamMemoryOp], list[str]]:
    """Apply hard blacklist, add-budget and mass-deletion guards to proposed memory ops."""
    accepted: list[DreamMemoryOp] = []
    rejected: list[str] = []
    adds_used = 0

    for item in ops:
        if item.op in {"add", "replace"}:
            reason = is_forbidden_memory_text(item.content)
            if reason is not None:
                rejected.append(f"{item.op}:{reason}")
                continue
        if item.op == "add":
            if adds_used >= config.max_memory_adds_per_run:
                rejected.append("add:budget_exceeded")
                continue
            adds_used += 1
        if item.op in {"replace", "remove"} and not item.old_text.strip():
            rejected.append(f"{item.op}:missing_old_text")
            continue
        accepted.append(item)

    # 防“做噩梦”批量误删画像：单次删除占比超阈值时中止整批记忆变更。
    profile_lines = [line for line in current.profile.splitlines() if line.strip()]
    if profile_lines:
        removed_profile = sum(
            1 for item in accepted if item.op == "remove" and item.category == "profile"
        )
        if removed_profile / len(profile_lines) > config.max_profile_delete_ratio:
            rejected.append("batch:profile_mass_delete_aborted")
            return [], rejected

    return accepted, rejected


def parse_evidence_href(href: str) -> tuple[str, str | None] | None:
    """Parse ``/agent?project=<pid>[&session=<sid>]``; reject every other path or scheme."""
    parts = urlsplit(href.strip())
    if parts.scheme or parts.netloc or parts.path != "/agent":
        return None
    query = parse_qs(parts.query, keep_blank_values=False)
    project_ids = query.get("project") or []
    if len(project_ids) != 1 or not _PROJECT_ID_RE.match(project_ids[0]):
        return None
    session_ids = query.get("session") or []
    if len(session_ids) > 1:
        return None
    session_id = session_ids[0] if session_ids else None
    if session_id is not None and not _SESSION_ID_RE.match(session_id):
        return None
    return project_ids[0], session_id


def effective_insight_cooldown_hours(state: DreamState, config: DreamConfig) -> int:
    if state.consecutive_dismissals >= config.dismiss_backoff_threshold:
        return max(config.insight_cooldown_hours, config.dismiss_backoff_hours)
    return config.insight_cooldown_hours


def is_dream_due(state: DreamState, *, now: datetime, config: DreamConfig) -> bool:
    """Cooldown + activity gate: idle users with no new activity since last Dream are skipped."""
    if state.last_activity_at is None:
        return False
    activity = _aware(state.last_activity_at)
    if state.last_dream_at is not None:
        last_dream = _aware(state.last_dream_at)
        if activity <= last_dream:
            return False
        if _aware(now) - last_dream < timedelta(hours=config.cooldown_hours):
            return False
    return True


def can_emit_insight(
    state: DreamState,
    proposal: DreamInsightProposal | None,
    *,
    now: datetime,
    config: DreamConfig,
    existing_loop_status: str | None = None,
) -> tuple[bool, str]:
    """Check cooldown, loop dedup and minimal content/link presence before persisting."""
    if proposal is None:
        return False, "none"
    if not proposal.title.strip() or not proposal.body.strip():
        return False, "empty_insight"
    if not proposal.evidence_links:
        return False, "missing_evidence"
    if existing_loop_status in {"nudged", "dismissed", "resolved"}:
        return False, f"loop_{existing_loop_status}"
    cooldown = effective_insight_cooldown_hours(state, config)
    if (
        state.last_insight_at is not None
        and cooldown > 0
        and _aware(now) - _aware(state.last_insight_at) < timedelta(hours=cooldown)
    ):
        return False, "insight_cooldown"
    return True, "ok"


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
