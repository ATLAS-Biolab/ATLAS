"""Read-only recent dialogue for Composer polishing; no reference expansion."""

from __future__ import annotations

from core.messages.models import MessageType, is_user_visible
from core.orchestration.draft_models import DraftEnhancementRequest
from core.session.ids import as_chat_session_id


async def read_draft_context(container, draft: DraftEnhancementRequest, config) -> list[str]:
    if not draft.session_id:
        return []
    messages = await container.sessions.get_messages(
        as_chat_session_id(draft.session_id),
        limit=config.history_messages,
        for_display=True,
    )
    return [
        f"Recent {message.message_type.value}: {message.display_content or message.content}"
        for message in reversed(messages)
        if message.message_type in {MessageType.USER_INPUT, MessageType.ASSISTANT_RESPONSE}
        and is_user_visible(message)
    ]
