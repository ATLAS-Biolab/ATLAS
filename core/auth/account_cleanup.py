"""Explicit private-record purge; published copies and minimal accounting/audit survive."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from core.auth.models import User
from core.providers.storage import DatabaseAdapter

_PRIVATE_ROWS = {
    "auth_identities": "user_id",
    "auth_sessions": "user_id",
    "auth_security_grants": "user_id",
    "auth_security_challenges": "user_id",
    "auth_challenges": "user_id",
    "auth_signup_grants": "user_id",
    "resource_secrets": "owner_user_id",
    "personal_llm_bindings": "user_id",
    "personal_llm_jobs": "user_id",
    "resource_bindings": "scope_user_id",
    "skill_settings": "owner_user_id",
    "user_skill_preferences": "user_id",
    "user_skill_revisions": "owner_user_id",
    "skill_usage": "user_id",
    "user_plugin_pack_opt_ins": "user_id",
    "platform_skill_stars": "user_id",
    "platform_skill_forks": "user_id",
    "community_skill_stars": "user_id",
    "community_skill_forks": "user_id",
    "skill_change_requests": "user_id",
    "community_publish_requests": "user_id",
    "announcement_reads": "user_id",
    "inbox_items": "user_id",
    "email_deliveries": "user_id",
    "project_join_requests": "user_id",
    "conversation_snapshot_viewers": "user_id",
    "project_tasks": "created_by",
    "auth_data_exports": "user_id",
}


async def purge_private_records(db: DatabaseAdapter, user: User) -> None:
    await db.execute(
        "DELETE FROM resource_mcp_tools WHERE resource_id IN "
        "(SELECT id FROM resource_bindings WHERE scope_user_id = ?)",
        {"user": user.id},
    )
    if user.email:
        for table in ("auth_challenges", "auth_signup_grants", "auth_access_challenges"):
            await db.execute(
                f"DELETE FROM {table} WHERE lower(email) = lower(?)", {"email": user.email}
            )
    await db.execute(
        "UPDATE project_shared_files SET owner_user_id = "
        "(SELECT p.owner_id FROM projects p WHERE p.id = project_shared_files.project_id) "
        "WHERE owner_user_id = ? AND EXISTS "
        "(SELECT 1 FROM projects p WHERE p.id = project_shared_files.project_id)",
        {"user": user.id},
    )
    enabled_community_rows = await db.fetch_all(
        "SELECT skill_id FROM user_skill_preferences "
        "WHERE user_id = ? AND layer = 'community' AND enabled = 1",
        {"user": user.id},
    )
    affected_community_ids = [str(row["skill_id"]) for row in enabled_community_rows]
    for table, column in _PRIVATE_ROWS.items():
        await db.execute(f"DELETE FROM {table} WHERE {column} = ?", {"user": user.id})
    from core.dream.repository import DreamRepository

    await DreamRepository(db).erase_user_data(user.id)
    await db.execute(
        "DELETE FROM skill_catalog WHERE layer = 'user' AND owner_user_id = ?",
        {"user": user.id},
    )
    for sid in affected_community_ids:
        await db.execute(
            "UPDATE community_skills SET enabled_user_count = ("
            "SELECT COUNT(*) FROM user_skill_preferences "
            "WHERE layer = 'community' AND skill_id = ? AND enabled = 1"
            ") WHERE skill_id = ?",
            {"skill_id": sid, "target_skill_id": sid},
        )
    await db.execute(
        "DELETE FROM agent_configs WHERE scope = 'user' AND created_by = ?", {"user": user.id}
    )
    await db.execute("DELETE FROM chat_sessions WHERE user_id = ?", {"user": user.id})
    await db.execute("DELETE FROM agent_runs WHERE user_id = ?", {"user": user.id})
    await db.execute("DELETE FROM conversation_snapshots WHERE created_by = ?", {"user": user.id})
    for table in ("community_skills",):
        await db.execute(
            f"UPDATE {table} SET publisher_username = ? WHERE publisher_user_id = ?",
            {"label": "[deleted]", "user": user.id},
        )
    await db.execute(
        "UPDATE users SET email = NULL, nickname = ?, password_hash = '', avatar_url = NULL, "
        "organization = NULL, phone = NULL, team_id = NULL, group_id = NULL, email_verified = 0, "
        "preferences = ?, settings = ?, is_active = 0, "
        "account_state = 'deleted', updated_at = ? WHERE id = ?",
        {
            "name": "[deleted]",
            "preferences": json.dumps({}),
            "settings": json.dumps({}),
            "at": datetime.now(UTC).isoformat(),
            "user": user.id,
        },
    )
