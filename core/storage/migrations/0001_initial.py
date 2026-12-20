"""Initial database schema for ATLAS (version 1).

Creates all tables, indexes, and canonical bootstrap rows on a fresh
SQLite or PostgreSQL database.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from core.providers.storage import DatabaseAdapter

# Tables ordered topologically so parent foreign-key tables precede children.
_TABLE_DDLS: tuple[tuple[str, str], ...] = (
    (
        "agent_configs",
        """
        CREATE TABLE IF NOT EXISTS agent_configs (
            agent_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            instructions TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            tools TEXT NOT NULL DEFAULT '[]',
            plugin_packages TEXT NOT NULL DEFAULT '[]',
            role TEXT,
            model TEXT,
            category TEXT NOT NULL DEFAULT 'worker',
            scope TEXT NOT NULL DEFAULT 'public',
            created_by TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            skills TEXT NOT NULL DEFAULT '[]',
            thinking_enabled INTEGER,
            thinking_effort TEXT,
            role_kind TEXT NOT NULL DEFAULT 'specialist',
            runtime_kind TEXT NOT NULL DEFAULT 'local',
            remote_config TEXT NOT NULL DEFAULT '{}',
            approval_policy TEXT NOT NULL DEFAULT 'bubble',
            skill_binding TEXT NOT NULL DEFAULT '{"mode":"none","ids":[],"preload":false}',
            mcp_binding TEXT NOT NULL DEFAULT '{"mode":"none","slugs":[]}',
            permission_rules TEXT NOT NULL DEFAULT '[]',
            limits TEXT NOT NULL DEFAULT '{}',
            memory_access TEXT DEFAULT NULL,
            CHECK(category IN ('worker', 'team_member', 'team_orchestration', 'main')),
            CHECK(scope IN ('public', 'user')),
            CHECK( (scope = 'user' AND created_by IS NOT NULL) OR (scope =
                'public' AND created_by IS NULL) )
        )
        """,
    ),
    (
        "announcements",
        """
        CREATE TABLE IF NOT EXISTS announcements (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            cover_image_url TEXT,
            category TEXT NOT NULL DEFAULT 'announcement',
            status TEXT NOT NULL DEFAULT 'published',
            expire_at TEXT,
            audience_snapshot_count INTEGER NOT NULL DEFAULT 0,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    (
        "app_config",
        """
        CREATE TABLE IF NOT EXISTS app_config (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """,
    ),
    (
        "assistant_dream_state",
        """
        CREATE TABLE IF NOT EXISTS assistant_dream_state (
            user_id TEXT PRIMARY KEY,
            last_dream_at TEXT NULL,
            last_activity_at TEXT NULL,
            assistant_cursor_index INTEGER NOT NULL DEFAULT -1,
            project_cursors TEXT NOT NULL DEFAULT '{}',
            last_insight_at TEXT NULL,
            consecutive_dismissals INTEGER NOT NULL DEFAULT 0,
            consecutive_failures INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    (
        "assistant_open_loops",
        """
        CREATE TABLE IF NOT EXISTS assistant_open_loops (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            summary TEXT NOT NULL,
            watch_hint TEXT NOT NULL,
            source_refs TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )
        """,
    ),
    (
        "assistant_pending_insights",
        """
        CREATE TABLE IF NOT EXISTS assistant_pending_insights (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            loop_id TEXT NULL,
            category TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            evidence_links TEXT NOT NULL DEFAULT '[]',
            state TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            resolved_at TEXT NULL
        )
        """,
    ),
    (
        "auth_access_challenges",
        """
        CREATE TABLE IF NOT EXISTS auth_access_challenges (
            id TEXT PRIMARY KEY,
            purpose TEXT NOT NULL,
            binding TEXT NOT NULL,
            email TEXT NOT NULL,
            epoch INTEGER NOT NULL,
            expires_at BIGINT NOT NULL
        )
        """,
    ),
    (
        "auth_challenges",
        """
        CREATE TABLE IF NOT EXISTS auth_challenges (
            id TEXT PRIMARY KEY,
            purpose TEXT NOT NULL,
            email TEXT NOT NULL,
            user_id TEXT,
            session_key TEXT,
            invite_id TEXT,
            expires_at BIGINT NOT NULL,
            epoch INTEGER NOT NULL DEFAULT 0
        )
        """,
    ),
    (
        "auth_data_exports",
        """
        CREATE TABLE IF NOT EXISTS auth_data_exports (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            epoch INTEGER NOT NULL,
            state TEXT NOT NULL,
            project_ids TEXT NOT NULL,
            expires_at BIGINT NOT NULL,
            created_at BIGINT NOT NULL,
            size_bytes BIGINT NOT NULL DEFAULT 0,
            file_count INTEGER NOT NULL DEFAULT 0
        )
        """,
    ),
    (
        "auth_deletions",
        """
        CREATE TABLE IF NOT EXISTS auth_deletions (
            user_id TEXT PRIMARY KEY,
            state TEXT NOT NULL,
            next_retry_at BIGINT NOT NULL,
            lease_until BIGINT NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            created_at BIGINT NOT NULL,
            updated_at BIGINT NOT NULL,
            completed_at BIGINT
        )
        """,
    ),
    (
        "auth_instance_setup",
        """
        CREATE TABLE IF NOT EXISTS auth_instance_setup (
            id INTEGER PRIMARY KEY,
            completed INTEGER NOT NULL DEFAULT 0,
            admin_id TEXT,
            completed_at BIGINT
        )
        """,
    ),
    (
        "auth_operation_guard",
        """
        CREATE TABLE IF NOT EXISTS auth_operation_guard (
            id INTEGER PRIMARY KEY,
            revision INTEGER NOT NULL DEFAULT 0
        )
        """,
    ),
    (
        "auth_operator_capabilities",
        """
        CREATE TABLE IF NOT EXISTS auth_operator_capabilities (
            id TEXT PRIMARY KEY,
            purpose TEXT NOT NULL,
            expires_at BIGINT NOT NULL,
            consumed INTEGER NOT NULL DEFAULT 0
        )
        """,
    ),
    (
        "auth_rate_limits",
        """
        CREATE TABLE IF NOT EXISTS auth_rate_limits (
            key TEXT PRIMARY KEY,
            hits INTEGER NOT NULL,
            expires_at BIGINT NOT NULL
        )
        """,
    ),
    (
        "auth_security_challenges",
        """
        CREATE TABLE IF NOT EXISTS auth_security_challenges (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            session_key TEXT NOT NULL,
            purpose TEXT NOT NULL,
            target TEXT NOT NULL,
            epoch INTEGER NOT NULL,
            expires_at BIGINT NOT NULL,
            grant_id TEXT
        )
        """,
    ),
    (
        "auth_security_events",
        """
        CREATE TABLE IF NOT EXISTS auth_security_events (
            id TEXT PRIMARY KEY,
            actor_id TEXT,
            target_id TEXT,
            action TEXT NOT NULL,
            outcome TEXT NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
    ),
    (
        "auth_security_grants",
        """
        CREATE TABLE IF NOT EXISTS auth_security_grants (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            session_key TEXT NOT NULL,
            purpose TEXT NOT NULL,
            target TEXT NOT NULL,
            epoch INTEGER NOT NULL,
            expires_at BIGINT NOT NULL,
            consumed INTEGER NOT NULL DEFAULT 0
        )
        """,
    ),
    (
        "auth_signup_grants",
        """
        CREATE TABLE IF NOT EXISTS auth_signup_grants (
            id TEXT PRIMARY KEY,
            email TEXT NOT NULL,
            invite_id TEXT,
            expires_at BIGINT NOT NULL,
            user_id TEXT
        )
        """,
    ),
    (
        "auth_verification_codes",
        """
        CREATE TABLE IF NOT EXISTS auth_verification_codes (
            key TEXT PRIMARY KEY,
            digest TEXT NOT NULL,
            expires_at BIGINT NOT NULL,
            failures INTEGER NOT NULL DEFAULT 0,
            consumed INTEGER NOT NULL DEFAULT 0
        )
        """,
    ),
    (
        "community_publish_requests",
        """
        CREATE TABLE IF NOT EXISTS community_publish_requests (
            request_id TEXT PRIMARY KEY,
            skill_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            username TEXT NOT NULL,
            skill_name TEXT NOT NULL DEFAULT '',
            skill_version TEXT NOT NULL DEFAULT '',
            skill_content TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'submitted',
            verdict TEXT NOT NULL DEFAULT 'unavailable',
            report_md TEXT NOT NULL DEFAULT '',
            review_model TEXT,
            admin_comment TEXT,
            reviewed_by TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            package_digest TEXT NOT NULL DEFAULT '',
            snapshot_relpath TEXT NOT NULL DEFAULT '',
            manifest_json TEXT NOT NULL DEFAULT '[]',
            security_report_json TEXT NOT NULL DEFAULT '{}',
            scanner_versions_json TEXT NOT NULL DEFAULT '{}',
            policy_digest TEXT NOT NULL DEFAULT '',
            reviewed_at TEXT,
            source_skill_id TEXT,
            CHECK(status IN ('submitted', 'approved', 'rejected')),
            CHECK(verdict IN ('ok', 'warn', 'blocker', 'unavailable'))
        )
        """,
    ),
    (
        "community_skill_forks",
        """
        CREATE TABLE IF NOT EXISTS community_skill_forks (
            skill_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (skill_id, user_id)
        )
        """,
    ),
    (
        "community_skill_stars",
        """
        CREATE TABLE IF NOT EXISTS community_skill_stars (
            skill_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (skill_id, user_id)
        )
        """,
    ),
    (
        "community_skills",
        """
        CREATE TABLE IF NOT EXISTS community_skills (
            skill_id TEXT PRIMARY KEY,
            publisher_user_id TEXT NOT NULL,
            publisher_username TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            version TEXT NOT NULL,
            copy_count INTEGER NOT NULL DEFAULT 0,
            published_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            star_count INTEGER NOT NULL DEFAULT 0,
            comment_count INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'published',
            status_reason TEXT,
            taken_down_by TEXT,
            taken_down_at TEXT,
            source_skill_id TEXT,
            enabled_user_count INTEGER NOT NULL DEFAULT 0
        )
        """,
    ),
    (
        "conversation_snapshots",
        """
        CREATE TABLE IF NOT EXISTS conversation_snapshots (
            id TEXT PRIMARY KEY,
            created_by TEXT NOT NULL,
            source_session_id TEXT NOT NULL,
            source_project_id TEXT,
            title TEXT NOT NULL DEFAULT '',
            audience TEXT NOT NULL,
            token_hash TEXT UNIQUE,
            message_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            revoked_at TEXT,
            token_encrypted TEXT
        )
        """,
    ),
    (
        "inbox_items",
        """
        CREATE TABLE IF NOT EXISTS inbox_items (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            data TEXT NOT NULL DEFAULT '{}',
            read_at TEXT,
            created_at TEXT NOT NULL
        )
        """,
    ),
    (
        "llm_catalog_overrides",
        """
        CREATE TABLE IF NOT EXISTS llm_catalog_overrides (
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            patch_json TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (entity_type, entity_id)
        )
        """,
    ),
    (
        "media_assets",
        """
        CREATE TABLE IF NOT EXISTS media_assets (
            asset_id TEXT NOT NULL,
            owner_user_id TEXT NOT NULL,
            project_id TEXT,
            session_id TEXT,
            mime_type TEXT NOT NULL,
            byte_size INTEGER NOT NULL,
            width INTEGER NOT NULL,
            height INTEGER NOT NULL,
            display_name TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (asset_id, owner_user_id)
        )
        """,
    ),
    (
        "model_registry_overrides",
        """
        CREATE TABLE IF NOT EXISTS model_registry_overrides (
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            patch_json TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (entity_type, entity_id)
        )
        """,
    ),
    (
        "platform_skill_deployments",
        """
        CREATE TABLE IF NOT EXISTS platform_skill_deployments (
            skill_id TEXT PRIMARY KEY,
            baseline_repo_version TEXT,
            baseline_repo_digest TEXT,
            baseline_runtime_digest TEXT,
            source_revision TEXT,
            deployed_at TEXT,
            deployed_by TEXT
        )
        """,
    ),
    (
        "platform_skill_forks",
        """
        CREATE TABLE IF NOT EXISTS platform_skill_forks (
            skill_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (skill_id, user_id)
        )
        """,
    ),
    (
        "platform_skill_revisions",
        """
        CREATE TABLE IF NOT EXISTS platform_skill_revisions (
            revision_id TEXT PRIMARY KEY,
            skill_id TEXT NOT NULL,
            version TEXT NOT NULL,
            package_digest TEXT NOT NULL,
            archive_path TEXT NOT NULL,
            source TEXT NOT NULL,
            actor_user_id TEXT,
            created_at TEXT NOT NULL,
            CHECK(source IN ('repo_reconcile', 'admin_upload', 'admin_edit',
                'change_request', 'community_promote', 'rollback',
                'system_reset'))
        )
        """,
    ),
    (
        "platform_skill_stars",
        """
        CREATE TABLE IF NOT EXISTS platform_skill_stars (
            skill_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (skill_id, user_id)
        )
        """,
    ),
    (
        "plugin_packages",
        """
        CREATE TABLE IF NOT EXISTS plugin_packages (
            package_id TEXT PRIMARY KEY,
            namespace TEXT NOT NULL,
            name TEXT NOT NULL,
            version TEXT NOT NULL DEFAULT '1.0.0',
            description TEXT NOT NULL DEFAULT '',
            tool_schemas TEXT NOT NULL DEFAULT '[]',
            entry_point TEXT NOT NULL DEFAULT '',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    (
        "project_cleanup_jobs",
        """
        CREATE TABLE IF NOT EXISTS project_cleanup_jobs (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            user_id TEXT,
            payload TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    (
        "registration_invites",
        """
        CREATE TABLE IF NOT EXISTS registration_invites (
            id TEXT PRIMARY KEY,
            token_digest TEXT NOT NULL UNIQUE,
            token TEXT,
            label TEXT NOT NULL,
            email TEXT,
            max_uses INTEGER NOT NULL,
            uses INTEGER NOT NULL DEFAULT 0,
            expires_at BIGINT NOT NULL,
            revoked INTEGER NOT NULL DEFAULT 0,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
    ),
    (
        "registration_redemptions",
        """
        CREATE TABLE IF NOT EXISTS registration_redemptions (
            id TEXT PRIMARY KEY,
            invite_id TEXT NOT NULL,
            user_id TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        )
        """,
    ),
    (
        "resource_bindings",
        """
        CREATE TABLE IF NOT EXISTS resource_bindings (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            slug TEXT NOT NULL,
            scope_key TEXT NOT NULL,
            scope_type TEXT NOT NULL,
            scope_user_id TEXT,
            enabled INTEGER NOT NULL DEFAULT 1,
            config TEXT NOT NULL DEFAULT '{}',
            credentials_ref TEXT,
            health_status TEXT NOT NULL DEFAULT 'unknown',
            health_message TEXT,
            origin TEXT NOT NULL DEFAULT 'local',
            source_ref TEXT,
            version TEXT,
            latest_version TEXT,
            update_status TEXT NOT NULL DEFAULT 'unknown',
            capabilities TEXT NOT NULL DEFAULT '[]',
            tags TEXT NOT NULL DEFAULT '[]',
            license TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            pack_ref TEXT
        )
        """,
    ),
    (
        "resource_mcp_tools",
        """
        CREATE TABLE IF NOT EXISTS resource_mcp_tools (
            resource_id TEXT PRIMARY KEY,
            config_digest TEXT NOT NULL,
            server_name TEXT,
            server_version TEXT,
            protocol_version TEXT,
            tools TEXT NOT NULL,
            discovered_at TEXT NOT NULL,
            error TEXT
        )
        """,
    ),
    (
        "resource_secrets",
        """
        CREATE TABLE IF NOT EXISTS resource_secrets (
            ref TEXT PRIMARY KEY,
            owner_user_id TEXT,
            ciphertext TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    (
        "skill_catalog",
        """
        CREATE TABLE IF NOT EXISTS skill_catalog (
            entry_key TEXT PRIMARY KEY,
            skill_id TEXT NOT NULL,
            layer TEXT NOT NULL,
            owner_user_id TEXT,
            project_id TEXT,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            triggers_json TEXT NOT NULL DEFAULT '[]',
            requires_json TEXT NOT NULL DEFAULT '[]',
            version TEXT NOT NULL DEFAULT '0.1.0',
            priority INTEGER NOT NULL DEFAULT 0,
            visibility TEXT NOT NULL DEFAULT 'public',
            status TEXT NOT NULL DEFAULT 'active',
            status_reason TEXT,
            is_system_template INTEGER NOT NULL DEFAULT 0,
            source_skill_id TEXT,
            forked_from TEXT,
            promoted_from TEXT,
            package_digest TEXT NOT NULL DEFAULT '',
            has_companions INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK(layer IN ('platform', 'community', 'user', 'project')),
            CHECK(visibility IN ('public', 'internal')),
            CHECK(status IN ( 'active', 'disabled', 'deleted', 'published',
                'unpublished', 'taken_down' )),
            CHECK(is_system_template IN (0, 1)),
            CHECK(has_companions IN (0, 1))
        )
        """,
    ),
    (
        "skill_change_requests",
        """
        CREATE TABLE IF NOT EXISTS skill_change_requests (
            request_id TEXT PRIMARY KEY,
            skill_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            base_version TEXT NOT NULL,
            proposed_content TEXT NOT NULL,
            diff TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'submitted',
            review_comment TEXT,
            applied_version TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK(status IN ('draft', 'submitted', 'approved', 'rejected'))
        )
        """,
    ),
    (
        "skill_comments",
        """
        CREATE TABLE IF NOT EXISTS skill_comments (
            comment_id TEXT PRIMARY KEY,
            scope TEXT NOT NULL,
            skill_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            username TEXT NOT NULL,
            body TEXT NOT NULL,
            parent_comment_id TEXT,
            reply_to_comment_id TEXT,
            reply_to_username TEXT,
            status TEXT NOT NULL DEFAULT 'visible',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK(scope IN ('community', 'platform')),
            CHECK(status IN ('visible', 'deleted'))
        )
        """,
    ),
    (
        "skill_settings",
        """
        CREATE TABLE IF NOT EXISTS skill_settings (
            setting_key TEXT PRIMARY KEY,
            skill_id TEXT NOT NULL,
            layer TEXT NOT NULL,
            owner_user_id TEXT,
            enabled INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL,
            updated_by TEXT,
            deleted INTEGER NOT NULL DEFAULT 0,
            CHECK(layer IN ('platform', 'user')),
            CHECK(enabled IN (0, 1))
        )
        """,
    ),
    (
        "skill_usage",
        """
        CREATE TABLE IF NOT EXISTS skill_usage (
            skill_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            use_count INTEGER NOT NULL DEFAULT 0,
            success_count INTEGER NOT NULL DEFAULT 0,
            last_used_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_id, skill_id)
        )
        """,
    ),
    (
        "traffic_usage",
        """
        CREATE TABLE IF NOT EXISTS traffic_usage (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            model TEXT NOT NULL,
            prompt_tokens INTEGER NOT NULL,
            completion_tokens INTEGER NOT NULL,
            total_tokens INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            session_id TEXT DEFAULT '',
            project_id TEXT DEFAULT '',
            cached_tokens INTEGER DEFAULT 0,
            credential_source TEXT,
            usage_source TEXT NOT NULL DEFAULT 'legacy_unknown'
        )
        """,
    ),
    (
        "user_plugin_pack_opt_ins",
        """
        CREATE TABLE IF NOT EXISTS user_plugin_pack_opt_ins (
            user_id TEXT NOT NULL,
            pack_id TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            credentials_ref TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_id, pack_id)
        )
        """,
    ),
    (
        "user_skill_preferences",
        """
        CREATE TABLE IF NOT EXISTS user_skill_preferences (
            user_id TEXT NOT NULL,
            layer TEXT NOT NULL DEFAULT 'platform',
            skill_id TEXT NOT NULL,
            enabled INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_id, layer, skill_id),
            CHECK(layer IN ('platform', 'user', 'community')),
            CHECK(enabled IN (0, 1))
        )
        """,
    ),
    (
        "user_skill_revisions",
        """
        CREATE TABLE IF NOT EXISTS user_skill_revisions (
            revision_id TEXT PRIMARY KEY,
            owner_user_id TEXT NOT NULL,
            skill_id TEXT NOT NULL,
            version TEXT NOT NULL,
            package_digest TEXT NOT NULL,
            archive_path TEXT NOT NULL,
            source TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK(source IN ( 'skill_publish', 'upload_zip', 'upload_md', 'fork', 'rollback' ))
        )
        """,
    ),
    (
        "user_storage_quotas",
        """
        CREATE TABLE IF NOT EXISTS user_storage_quotas (
            user_id TEXT PRIMARY KEY,
            quota_bytes BIGINT,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    (
        "users",
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL UNIQUE,
            email TEXT,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user',
            is_active INTEGER NOT NULL DEFAULT 1,
            is_banned INTEGER NOT NULL DEFAULT 0,
            organization TEXT,
            phone TEXT,
            team_id TEXT,
            group_id TEXT,
            email_verified INTEGER NOT NULL DEFAULT 0,
            preferences TEXT NOT NULL DEFAULT '{}',
            settings TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            nickname TEXT NOT NULL DEFAULT '',
            avatar_url TEXT,
            auth_epoch INTEGER NOT NULL DEFAULT 0,
            account_state TEXT NOT NULL DEFAULT 'active'
        )
        """,
    ),
    (
        "workspace_storage_usage",
        """
        CREATE TABLE IF NOT EXISTS workspace_storage_usage (
            kind TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            used_bytes BIGINT NOT NULL DEFAULT 0,
            file_count INTEGER NOT NULL DEFAULT 0,
            scanned_at TEXT,
            dirty INTEGER NOT NULL DEFAULT 0,
            scanning INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (kind, scope_id)
        )
        """,
    ),
    (
        "announcement_reads",
        """
        CREATE TABLE IF NOT EXISTS announcement_reads (
            announcement_id TEXT NOT NULL REFERENCES announcements(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            read_at TEXT,
            PRIMARY KEY (announcement_id, user_id)
        )
        """,
    ),
    (
        "auth_identities",
        """
        CREATE TABLE IF NOT EXISTS auth_identities (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            provider TEXT NOT NULL,
            subject TEXT NOT NULL,
            profile TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (provider, subject)
        )
        """,
    ),
    (
        "auth_sessions",
        """
        CREATE TABLE IF NOT EXISTS auth_sessions (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1
        )
        """,
    ),
    (
        "chat_sessions",
        """
        CREATE TABLE IF NOT EXISTS chat_sessions (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT NOT NULL DEFAULT '',
            is_active INTEGER NOT NULL DEFAULT 1,
            settings TEXT NOT NULL DEFAULT '{}',
            metadata TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            project_id TEXT,
            parent_session_id TEXT,
            seen_run_id TEXT,
            history_revision BIGINT NOT NULL DEFAULT 0,
            kind TEXT NOT NULL DEFAULT 'chat',
            preferences_json TEXT NOT NULL DEFAULT '{}'
        )
        """,
    ),
    (
        "conversation_snapshot_resources",
        """
        CREATE TABLE IF NOT EXISTS conversation_snapshot_resources (
            id TEXT NOT NULL,
            snapshot_id TEXT NOT NULL REFERENCES conversation_snapshots(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            size_bytes BIGINT NOT NULL DEFAULT 0,
            sha256 TEXT NOT NULL,
            PRIMARY KEY (snapshot_id, id)
        )
        """,
    ),
    (
        "conversation_snapshot_viewers",
        """
        CREATE TABLE IF NOT EXISTS conversation_snapshot_viewers (
            snapshot_id TEXT NOT NULL REFERENCES conversation_snapshots(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            PRIMARY KEY (snapshot_id, user_id)
        )
        """,
    ),
    (
        "email_deliveries",
        """
        CREATE TABLE IF NOT EXISTS email_deliveries (
            id TEXT PRIMARY KEY,
            announcement_id TEXT NOT NULL REFERENCES announcements(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            address TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            error TEXT,
            retry_count INTEGER NOT NULL DEFAULT 0,
            locked_at TEXT,
            next_retry_at TEXT,
            sent_at TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(announcement_id, user_id)
        )
        """,
    ),
    (
        "personal_llm_bindings",
        """
        CREATE TABLE IF NOT EXISTS personal_llm_bindings (
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            provider_id TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            model_ids TEXT NOT NULL,
            ciphertext TEXT NOT NULL,
            revision TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_id, provider_id)
        )
        """,
    ),
    (
        "projects",
        """
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            settings TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'active'
        )
        """,
    ),
    (
        "agent_runs",
        """
        CREATE TABLE IF NOT EXISTS agent_runs (
            run_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            project_id TEXT,
            state TEXT NOT NULL,
            trigger_source TEXT NOT NULL DEFAULT 'user',
            started_at TEXT NOT NULL,
            ended_at TEXT,
            instance_id TEXT NOT NULL DEFAULT '',
            heartbeat_at TEXT NOT NULL,
            last_message_index INTEGER NOT NULL DEFAULT 0,
            outcome_reason TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'query',
            agent_id TEXT,
            parent_run_id TEXT,
            parent_session_id TEXT,
            occupancy_id TEXT NOT NULL DEFAULT '',
            generation INTEGER NOT NULL DEFAULT 0,
            user_message_id TEXT,
            pending_ops TEXT
        )
        """,
    ),
    (
        "media_session_grants",
        """
        CREATE TABLE IF NOT EXISTS media_session_grants (
            asset_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            PRIMARY KEY (asset_id, user_id, session_id),
            FOREIGN KEY (asset_id, user_id) REFERENCES media_assets(asset_id,
                owner_user_id) ON DELETE CASCADE
        )
        """,
    ),
    (
        "messages",
        """
        CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            message_type TEXT NOT NULL,
            content TEXT NOT NULL,
            display_content TEXT NOT NULL DEFAULT '',
            tool_name TEXT,
            tool_params TEXT,
            tool_result TEXT,
            tool_call_id TEXT,
            tool_calls TEXT,
            display_style TEXT NOT NULL DEFAULT 'default',
            is_error INTEGER NOT NULL DEFAULT 0,
            llm_mode TEXT,
            original_role TEXT,
            metadata TEXT NOT NULL DEFAULT '{}',
            message_index INTEGER NOT NULL DEFAULT 0,
            llm_call_seq INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            content_parts TEXT NOT NULL DEFAULT '[]'
        )
        """,
    ),
    (
        "personal_llm_jobs",
        """
        CREATE TABLE IF NOT EXISTS personal_llm_jobs (
            session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            job_id TEXT NOT NULL,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            selection_id TEXT NOT NULL,
            claimed INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (session_id, job_id)
        )
        """,
    ),
    (
        "project_invite_settings",
        """
        CREATE TABLE IF NOT EXISTS project_invite_settings (
            project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
            join_mode TEXT NOT NULL DEFAULT 'direct',
            link_secret TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK(join_mode IN ('direct', 'approval'))
        )
        """,
    ),
    (
        "project_join_requests",
        """
        CREATE TABLE IF NOT EXISTS project_join_requests (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            decided_at TEXT,
            decided_by TEXT,
            UNIQUE(project_id, user_id),
            CHECK(status IN ('pending', 'approved', 'rejected'))
        )
        """,
    ),
    (
        "project_members",
        """
        CREATE TABLE IF NOT EXISTS project_members (
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            role TEXT NOT NULL,
            added_at TEXT NOT NULL,
            PRIMARY KEY (project_id, user_id)
        )
        """,
    ),
    (
        "project_shared_files",
        """
        CREATE TABLE IF NOT EXISTS project_shared_files (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            path TEXT NOT NULL,
            published_by_user_id TEXT NOT NULL,
            owner_user_id TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            sha256 TEXT NOT NULL,
            size_bytes BIGINT NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(project_id, path)
        )
        """,
    ),
    (
        "project_tasks",
        """
        CREATE TABLE IF NOT EXISTS project_tasks (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            state TEXT NOT NULL,
            created_by TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            assigned_agent_id TEXT,
            run_id TEXT,
            result TEXT NOT NULL DEFAULT '',
            metadata TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    (
        "session_queued_messages",
        """
        CREATE TABLE IF NOT EXISTS session_queued_messages (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
    ),
    (
        "team_runs",
        """
        CREATE TABLE IF NOT EXISTS team_runs (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
            team_profile_id TEXT NOT NULL,
            goal TEXT NOT NULL,
            state TEXT NOT NULL,
            active_round INTEGER NOT NULL DEFAULT 0,
            coordinator_state TEXT NOT NULL DEFAULT 'null',
            agent_states TEXT NOT NULL DEFAULT '[]',
            tasks TEXT NOT NULL DEFAULT '[]',
            interventions TEXT NOT NULL DEFAULT '[]',
            worktree_root TEXT NOT NULL,
            created_by TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            artifacts TEXT NOT NULL DEFAULT '[]',
            metadata TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    (
        "team_run_bindings",
        """
        CREATE TABLE IF NOT EXISTS team_run_bindings (
            session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            active_team_run_id TEXT NOT NULL REFERENCES team_runs(id) ON DELETE CASCADE,
            state TEXT NOT NULL,
            last_injected_at TEXT,
            PRIMARY KEY (session_id, active_team_run_id)
        )
        """,
    ),
)

_INDEX_DDLS: tuple[tuple[str, str], ...] = (
    (
        "idx_agent_configs_category",
        ("CREATE INDEX IF NOT EXISTS idx_agent_configs_category ON agent_configs(category)"),
    ),
    (
        "idx_agent_configs_created_by",
        ("CREATE INDEX IF NOT EXISTS idx_agent_configs_created_by ON agent_configs(created_by)"),
    ),
    (
        "idx_agent_configs_scope",
        "CREATE INDEX IF NOT EXISTS idx_agent_configs_scope ON agent_configs(scope)",
    ),
    (
        "idx_announcements_status_created",
        (
            "CREATE INDEX IF NOT EXISTS idx_announcements_status_created ON "
            "announcements(status, created_at DESC)"
        ),
    ),
    (
        "idx_dream_state_activity",
        (
            "CREATE INDEX IF NOT EXISTS idx_dream_state_activity ON "
            "assistant_dream_state(last_activity_at, last_dream_at)"
        ),
    ),
    (
        "idx_open_loops_user_status",
        (
            "CREATE INDEX IF NOT EXISTS idx_open_loops_user_status ON "
            "assistant_open_loops(user_id, status, expires_at)"
        ),
    ),
    (
        "idx_pending_insights_user_state",
        (
            "CREATE INDEX IF NOT EXISTS idx_pending_insights_user_state ON "
            "assistant_pending_insights(user_id, state, created_at)"
        ),
    ),
    (
        "idx_auth_exports_owner",
        (
            "CREATE INDEX IF NOT EXISTS idx_auth_exports_owner ON "
            "auth_data_exports(user_id,expires_at)"
        ),
    ),
    (
        "idx_auth_deletion_retry",
        ("CREATE INDEX IF NOT EXISTS idx_auth_deletion_retry ON auth_deletions(next_retry_at)"),
    ),
    (
        "idx_auth_security_challenges_user",
        (
            "CREATE INDEX IF NOT EXISTS idx_auth_security_challenges_user ON "
            "auth_security_challenges(user_id)"
        ),
    ),
    (
        "idx_auth_events_target_time",
        (
            "CREATE INDEX IF NOT EXISTS idx_auth_events_target_time ON "
            "auth_security_events(target_id,created_at,id)"
        ),
    ),
    (
        "idx_auth_security_grants_user",
        (
            "CREATE INDEX IF NOT EXISTS idx_auth_security_grants_user ON "
            "auth_security_grants(user_id)"
        ),
    ),
    (
        "idx_community_publish_requests_skill",
        (
            "CREATE INDEX IF NOT EXISTS idx_community_publish_requests_skill ON "
            "community_publish_requests(skill_id)"
        ),
    ),
    (
        "idx_community_publish_requests_status",
        (
            "CREATE INDEX IF NOT EXISTS idx_community_publish_requests_status ON "
            "community_publish_requests(status)"
        ),
    ),
    (
        "idx_community_publish_requests_user",
        (
            "CREATE INDEX IF NOT EXISTS idx_community_publish_requests_user ON "
            "community_publish_requests(user_id)"
        ),
    ),
    (
        "idx_community_skills_copy",
        ("CREATE INDEX IF NOT EXISTS idx_community_skills_copy ON community_skills(copy_count)"),
    ),
    (
        "idx_community_skills_source",
        (
            "CREATE INDEX IF NOT EXISTS idx_community_skills_source ON "
            "community_skills(publisher_user_id, source_skill_id)"
        ),
    ),
    (
        "idx_community_skills_status",
        ("CREATE INDEX IF NOT EXISTS idx_community_skills_status ON community_skills(status)"),
    ),
    (
        "idx_conversation_snapshots_creator",
        (
            "CREATE INDEX IF NOT EXISTS idx_conversation_snapshots_creator ON "
            "conversation_snapshots(created_by, created_at)"
        ),
    ),
    (
        "idx_inbox_items_unread_event",
        (
            "CREATE INDEX IF NOT EXISTS idx_inbox_items_unread_event ON "
            "inbox_items(event_type, user_id) WHERE read_at IS NULL"
        ),
    ),
    (
        "idx_inbox_items_user_created",
        (
            "CREATE INDEX IF NOT EXISTS idx_inbox_items_user_created ON "
            "inbox_items(user_id, created_at DESC, id DESC)"
        ),
    ),
    (
        "idx_inbox_items_user_unread",
        ("CREATE INDEX IF NOT EXISTS idx_inbox_items_user_unread ON inbox_items(user_id, read_at)"),
    ),
    (
        "idx_media_assets_owner",
        ("CREATE INDEX IF NOT EXISTS idx_media_assets_owner ON media_assets(owner_user_id)"),
    ),
    (
        "idx_media_assets_session",
        ("CREATE INDEX IF NOT EXISTS idx_media_assets_session ON media_assets(session_id)"),
    ),
    (
        "idx_platform_forks_user",
        ("CREATE INDEX IF NOT EXISTS idx_platform_forks_user ON platform_skill_forks(user_id)"),
    ),
    (
        "idx_platform_skill_revisions_skill_created",
        (
            "CREATE INDEX IF NOT EXISTS idx_platform_skill_revisions_skill_created ON "
            "platform_skill_revisions(skill_id, created_at)"
        ),
    ),
    (
        "idx_platform_stars_user",
        ("CREATE INDEX IF NOT EXISTS idx_platform_stars_user ON platform_skill_stars(user_id)"),
    ),
    (
        "idx_plugin_packages_active",
        ("CREATE INDEX IF NOT EXISTS idx_plugin_packages_active ON plugin_packages(is_active)"),
    ),
    (
        "idx_plugin_packages_namespace",
        (
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_plugin_packages_namespace ON "
            "plugin_packages(namespace)"
        ),
    ),
    (
        "idx_project_cleanup_jobs_status",
        (
            "CREATE INDEX IF NOT EXISTS idx_project_cleanup_jobs_status ON "
            "project_cleanup_jobs(status)"
        ),
    ),
    (
        "idx_resource_bindings_kind_slug",
        (
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_resource_bindings_kind_slug ON "
            "resource_bindings(scope_key, kind, slug)"
        ),
    ),
    (
        "idx_resource_bindings_pack_ref",
        (
            "CREATE INDEX IF NOT EXISTS idx_resource_bindings_pack_ref ON "
            "resource_bindings(pack_ref)"
        ),
    ),
    (
        "idx_resource_bindings_scope",
        ("CREATE INDEX IF NOT EXISTS idx_resource_bindings_scope ON resource_bindings(scope_key)"),
    ),
    (
        "idx_resource_secrets_owner",
        (
            "CREATE INDEX IF NOT EXISTS idx_resource_secrets_owner ON "
            "resource_secrets(owner_user_id)"
        ),
    ),
    (
        "idx_skill_catalog_layer_status",
        (
            "CREATE INDEX IF NOT EXISTS idx_skill_catalog_layer_status ON "
            "skill_catalog(layer, status)"
        ),
    ),
    (
        "idx_skill_catalog_name",
        "CREATE INDEX IF NOT EXISTS idx_skill_catalog_name ON skill_catalog(name)",
    ),
    (
        "idx_skill_catalog_owner_layer_status",
        (
            "CREATE INDEX IF NOT EXISTS idx_skill_catalog_owner_layer_status ON "
            "skill_catalog(owner_user_id, layer, status)"
        ),
    ),
    (
        "idx_skill_catalog_skill_id",
        ("CREATE INDEX IF NOT EXISTS idx_skill_catalog_skill_id ON skill_catalog(skill_id)"),
    ),
    (
        "uq_skill_catalog_platform_name",
        (
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_skill_catalog_platform_name ON "
            "skill_catalog(LOWER(name)) WHERE layer = 'platform' AND status != 'deleted'"
        ),
    ),
    (
        "uq_skill_catalog_user_name",
        (
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_skill_catalog_user_name ON "
            "skill_catalog(owner_user_id, LOWER(name)) WHERE layer = 'user' AND "
            "status != 'deleted'"
        ),
    ),
    (
        "idx_skill_change_requests_status",
        (
            "CREATE INDEX IF NOT EXISTS idx_skill_change_requests_status ON "
            "skill_change_requests(status)"
        ),
    ),
    (
        "idx_skill_change_requests_user",
        (
            "CREATE INDEX IF NOT EXISTS idx_skill_change_requests_user ON "
            "skill_change_requests(user_id)"
        ),
    ),
    (
        "idx_skill_comments_status",
        (
            "CREATE INDEX IF NOT EXISTS idx_skill_comments_status ON "
            "skill_comments(scope, status, updated_at)"
        ),
    ),
    (
        "idx_skill_comments_target_thread_created",
        (
            "CREATE INDEX IF NOT EXISTS idx_skill_comments_target_thread_created ON "
            "skill_comments(scope, skill_id, parent_comment_id, created_at)"
        ),
    ),
    (
        "idx_skill_comments_user",
        ("CREATE INDEX IF NOT EXISTS idx_skill_comments_user ON skill_comments(user_id)"),
    ),
    (
        "idx_skill_settings_deleted",
        ("CREATE INDEX IF NOT EXISTS idx_skill_settings_deleted ON skill_settings(deleted)"),
    ),
    (
        "idx_skill_settings_enabled",
        ("CREATE INDEX IF NOT EXISTS idx_skill_settings_enabled ON skill_settings(enabled)"),
    ),
    (
        "idx_skill_settings_skill",
        ("CREATE INDEX IF NOT EXISTS idx_skill_settings_skill ON skill_settings(skill_id)"),
    ),
    (
        "idx_skill_usage_count",
        "CREATE INDEX IF NOT EXISTS idx_skill_usage_count ON skill_usage(use_count)",
    ),
    (
        "idx_skill_usage_skill",
        "CREATE INDEX IF NOT EXISTS idx_skill_usage_skill ON skill_usage(skill_id)",
    ),
    (
        "idx_traffic_usage_created_at",
        ("CREATE INDEX IF NOT EXISTS idx_traffic_usage_created_at ON traffic_usage(created_at)"),
    ),
    (
        "idx_traffic_usage_session",
        ("CREATE INDEX IF NOT EXISTS idx_traffic_usage_session ON traffic_usage(session_id)"),
    ),
    (
        "idx_traffic_usage_username",
        ("CREATE INDEX IF NOT EXISTS idx_traffic_usage_username ON traffic_usage(username)"),
    ),
    (
        "idx_user_plugin_pack_opt_ins_user",
        (
            "CREATE INDEX IF NOT EXISTS idx_user_plugin_pack_opt_ins_user ON "
            "user_plugin_pack_opt_ins(user_id)"
        ),
    ),
    (
        "idx_user_skill_prefs_layer_skill",
        (
            "CREATE INDEX IF NOT EXISTS idx_user_skill_prefs_layer_skill ON "
            "user_skill_preferences(layer, skill_id, enabled)"
        ),
    ),
    (
        "idx_user_skill_revisions_owner_skill_created",
        (
            "CREATE INDEX IF NOT EXISTS idx_user_skill_revisions_owner_skill_created ON "
            "user_skill_revisions(owner_user_id, skill_id, created_at)"
        ),
    ),
    (
        "idx_users_created_id",
        "CREATE INDEX IF NOT EXISTS idx_users_created_id ON users(created_at,id)",
    ),
    (
        "idx_users_email_canonical",
        (
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_canonical ON "
            "users(lower(email)) WHERE email IS NOT NULL AND email != ''"
        ),
    ),
    (
        "idx_users_email_unique",
        (
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_unique ON users(email) "
            "WHERE email IS NOT NULL AND email != ''"
        ),
    ),
    (
        "idx_workspace_storage_usage_dirty",
        (
            "CREATE INDEX IF NOT EXISTS idx_workspace_storage_usage_dirty ON "
            "workspace_storage_usage(dirty)"
        ),
    ),
    (
        "idx_workspace_storage_usage_user",
        (
            "CREATE INDEX IF NOT EXISTS idx_workspace_storage_usage_user ON "
            "workspace_storage_usage(user_id)"
        ),
    ),
    (
        "idx_announcement_reads_user",
        ("CREATE INDEX IF NOT EXISTS idx_announcement_reads_user ON announcement_reads(user_id)"),
    ),
    (
        "idx_auth_identities_user_id",
        ("CREATE INDEX IF NOT EXISTS idx_auth_identities_user_id ON auth_identities(user_id)"),
    ),
    (
        "idx_auth_sessions_user",
        ("CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id, is_active)"),
    ),
    (
        "idx_chat_sessions_kind_updated_desc",
        (
            "CREATE INDEX IF NOT EXISTS idx_chat_sessions_kind_updated_desc ON "
            "chat_sessions(kind, updated_at DESC) WHERE parent_session_id IS NULL"
        ),
    ),
    (
        "idx_chat_sessions_parent_session",
        (
            "CREATE INDEX IF NOT EXISTS idx_chat_sessions_parent_session ON "
            "chat_sessions(parent_session_id) WHERE parent_session_id IS NOT NULL"
        ),
    ),
    (
        "idx_chat_sessions_project",
        ("CREATE INDEX IF NOT EXISTS idx_chat_sessions_project ON chat_sessions(project_id)"),
    ),
    (
        "idx_chat_sessions_updated_desc",
        (
            "CREATE INDEX IF NOT EXISTS idx_chat_sessions_updated_desc ON "
            "chat_sessions(updated_at DESC) WHERE parent_session_id IS NULL"
        ),
    ),
    (
        "idx_chat_sessions_user_project_updated",
        (
            "CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_project_updated ON "
            "chat_sessions(user_id, project_id, updated_at) WHERE is_active = 1 AND "
            "parent_session_id IS NULL AND kind = 'chat'"
        ),
    ),
    (
        "idx_chat_sessions_user_project_updated_desc",
        (
            "CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_project_updated_desc ON "
            "chat_sessions(user_id, project_id, updated_at DESC)"
        ),
    ),
    (
        "idx_chat_sessions_user_updated",
        (
            "CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_updated ON "
            "chat_sessions(user_id, updated_at DESC)"
        ),
    ),
    (
        "uq_chat_sessions_assistant",
        (
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_chat_sessions_assistant ON "
            "chat_sessions(user_id) WHERE kind = 'assistant'"
        ),
    ),
    (
        "idx_conversation_snapshot_viewers_user",
        (
            "CREATE INDEX IF NOT EXISTS idx_conversation_snapshot_viewers_user ON "
            "conversation_snapshot_viewers(user_id)"
        ),
    ),
    (
        "idx_email_deliveries_queue",
        (
            "CREATE INDEX IF NOT EXISTS idx_email_deliveries_queue ON "
            "email_deliveries(status, next_retry_at, created_at)"
        ),
    ),
    (
        "idx_email_deliveries_user",
        ("CREATE INDEX IF NOT EXISTS idx_email_deliveries_user ON email_deliveries(user_id)"),
    ),
    (
        "idx_agent_runs_parent_session",
        (
            "CREATE INDEX IF NOT EXISTS idx_agent_runs_parent_session ON "
            "agent_runs(parent_session_id)"
        ),
    ),
    (
        "idx_agent_runs_parent_session_started",
        (
            "CREATE INDEX IF NOT EXISTS idx_agent_runs_parent_session_started ON "
            "agent_runs(parent_session_id, started_at DESC)"
        ),
    ),
    (
        "idx_agent_runs_session",
        "CREATE INDEX IF NOT EXISTS idx_agent_runs_session ON agent_runs(session_id)",
    ),
    (
        "idx_agent_runs_session_started",
        (
            "CREATE INDEX IF NOT EXISTS idx_agent_runs_session_started ON "
            "agent_runs(session_id, started_at, run_id, state) WHERE kind = 'query'"
        ),
    ),
    (
        "idx_agent_runs_session_started_desc",
        (
            "CREATE INDEX IF NOT EXISTS idx_agent_runs_session_started_desc ON "
            "agent_runs(session_id, started_at DESC)"
        ),
    ),
    (
        "idx_agent_runs_state",
        "CREATE INDEX IF NOT EXISTS idx_agent_runs_state ON agent_runs(state)",
    ),
    (
        "idx_agent_runs_user_project_ended",
        (
            "CREATE INDEX IF NOT EXISTS idx_agent_runs_user_project_ended ON "
            "agent_runs(user_id, project_id, ended_at) WHERE state = 'done' AND "
            "kind = 'query' AND ended_at IS NOT NULL AND ended_at <> ''"
        ),
    ),
    (
        "idx_agent_runs_user_state",
        ("CREATE INDEX IF NOT EXISTS idx_agent_runs_user_state ON agent_runs(user_id, state)"),
    ),
    (
        "idx_media_session_grants_session",
        (
            "CREATE INDEX IF NOT EXISTS idx_media_session_grants_session ON "
            "media_session_grants(session_id)"
        ),
    ),
    (
        "idx_messages_session",
        ("CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, message_index)"),
    ),
    (
        "idx_messages_session_type",
        (
            "CREATE INDEX IF NOT EXISTS idx_messages_session_type ON "
            "messages(session_id, message_type, message_index)"
        ),
    ),
    (
        "idx_project_join_requests_status",
        (
            "CREATE INDEX IF NOT EXISTS idx_project_join_requests_status ON "
            "project_join_requests(project_id, status)"
        ),
    ),
    (
        "idx_project_members_user",
        ("CREATE INDEX IF NOT EXISTS idx_project_members_user ON project_members(user_id)"),
    ),
    (
        "idx_project_shared_files_owner",
        (
            "CREATE INDEX IF NOT EXISTS idx_project_shared_files_owner ON "
            "project_shared_files(project_id, owner_user_id)"
        ),
    ),
    (
        "idx_project_tasks_project",
        ("CREATE INDEX IF NOT EXISTS idx_project_tasks_project ON project_tasks(project_id)"),
    ),
    (
        "uq_session_queued_messages_order",
        (
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_session_queued_messages_order ON "
            "session_queued_messages(session_id, seq)"
        ),
    ),
    (
        "idx_team_runs_project",
        "CREATE INDEX IF NOT EXISTS idx_team_runs_project ON team_runs(project_id)",
    ),
    (
        "idx_team_runs_session",
        "CREATE INDEX IF NOT EXISTS idx_team_runs_session ON team_runs(session_id)",
    ),
    (
        "idx_team_run_bindings_session",
        (
            "CREATE INDEX IF NOT EXISTS idx_team_run_bindings_session ON "
            "team_run_bindings(session_id)"
        ),
    ),
)

_DEFAULT_AGENTS: tuple[dict[str, Any], ...] = (
    {
        "agent_id": "atlas",
        "name": "Atlas",
        "instructions": "",
        "description": "平台主智能体。提示词只读，可配工具与技能。",
        "tools": "[]",
        "plugin_packages": "[]",
        "role": "atlas",
        "model": None,
        "category": "main",
        "scope": "public",
        "created_by": None,
        "is_active": 1,
        "skills": "[]",
        "thinking_enabled": None,
        "thinking_effort": None,
        "role_kind": "primary",
        "runtime_kind": "local",
        "remote_config": "{}",
        "approval_policy": "bubble",
        "skill_binding": '{"mode": "catalog", "ids": [], "preload": false}',
        "mcp_binding": '{"mode":"none","slugs":[]}',
        "permission_rules": "[]",
        "limits": "{}",
        "memory_access": None,
    },
    {
        "agent_id": "general",
        "name": "通用子代理",
        "instructions": (
            "你是通用执行子代理，负责在独立上下文中高质量完成主智能体委派的具体任务。"
            "\n"
            "工作原则：\n"
            "- 严格围绕主智能体给出的任务目标和边界开展工作，不自行扩大范围或修改无"
            "关文件。\n"
            "- 所有结论以实际读取的文件、命令输出或工具结果为依据；遇到权限受限或环"
            "境缺口时直接如实回报。\n"
            "- 完成后向主智能体返回清晰、结构化的结果摘要，并列出涉及或修改的准确虚"
            "拟文件路径。"
        ),
        "description": (
            "默认通用继承子代理：继承主智能体当前工具集，"
            "在独立上下文中承接主智能体分拆的通用任务（调研、编码、数据分析、文档整理等）。"
        ),
        "tools": '["*"]',
        "plugin_packages": "[]",
        "role": "general",
        "model": None,
        "category": "worker",
        "scope": "public",
        "created_by": None,
        "is_active": 1,
        "skills": "[]",
        "thinking_enabled": None,
        "thinking_effort": None,
        "role_kind": "generic",
        "runtime_kind": "local",
        "remote_config": "{}",
        "approval_policy": "bubble",
        "skill_binding": '{"mode": "none", "ids": [], "preload": false}',
        "mcp_binding": '{"mode": "inherit", "slugs": []}',
        "permission_rules": "[]",
        "limits": "{}",
        "memory_access": None,
    },
)


class InitialSchemaMigration:
    version = 1
    description = "initial schema"

    async def up(self, adapter: DatabaseAdapter) -> None:
        for _name, ddl in _TABLE_DDLS:
            await adapter.execute(ddl)
        for _name, ddl in _INDEX_DDLS:
            await adapter.execute(ddl)

        await adapter.execute(
            "INSERT INTO auth_instance_setup (id, completed, admin_id, completed_at) "
            "VALUES (1, 0, NULL, NULL) ON CONFLICT(id) DO NOTHING"
        )
        await adapter.execute(
            "INSERT INTO auth_operation_guard (id, revision) "
            "VALUES (1, 0) ON CONFLICT(id) DO NOTHING"
        )

        now = datetime.now(UTC).isoformat()
        for agent in _DEFAULT_AGENTS:
            params = {**agent, "created_at": now, "updated_at": now}
            cols = ", ".join(params.keys())
            placeholders = ", ".join("?" for _ in params)
            await adapter.execute(
                f"INSERT INTO agent_configs ({cols}) VALUES ({placeholders}) "
                "ON CONFLICT(agent_id) DO NOTHING",
                params,
            )

    async def down(self, adapter: DatabaseAdapter) -> None:
        for idx_name, _ddl in reversed(_INDEX_DDLS):
            await adapter.execute(f"DROP INDEX IF EXISTS {idx_name}")
        for table_name, _ddl in reversed(_TABLE_DDLS):
            await adapter.execute(f"DROP TABLE IF EXISTS {table_name}")


migration = InitialSchemaMigration()
