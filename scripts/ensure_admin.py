#!/usr/bin/env python3
"""Smart first-admin initializer for local ATLAS installations.

Checks whether the configured database already has an active administrator:
- If an active admin exists, exits 0 immediately without modifying anything.
- If no active admin exists and stdin is an interactive terminal, prompts for
  username/email/nickname/password and creates the initial admin via AuthService.
- If stdin is non-interactive, prints a short hint and exits 0 without hanging.
"""

from __future__ import annotations

import asyncio
import getpass
import sys
from collections.abc import Callable
from pathlib import Path

from core.auth.errors import AuthError
from core.auth.models import Role
from core.auth.password import Pbkdf2PasswordHasher
from core.auth.repository import AuthSessionRepository, UserRepository
from core.auth.service import AuthService
from core.auth.validation import (
    normalize_email,
    normalize_nickname,
    normalize_username,
    validate_password,
    validate_password_confirm,
)
from core.config import load_settings
from core.providers.storage import DatabaseAdapter
from core.storage import build_database_adapter
from core.storage.migration import MigrationManager

_ERROR_HINTS: dict[str, str] = {
    "username_invalid": "用户名需 3-11 位、字母开头，仅含字母/数字/_/-",
    "username_taken": "该用户名已存在，请换一个",
    "email_invalid": "邮箱格式不正确，请重新输入",
    "email_taken": "该邮箱已被使用，请换一个",
    "nickname_required": "昵称不能为空",
    "nickname_too_long": "昵称最多 32 个字符",
    "password_too_short": "密码至少 8 位",
    "password_too_long": "密码最多 128 位",
    "password_needs_letter_and_digit": "密码需同时包含字母和数字",
    "password_confirm_mismatch": "两次输入的密码不一致，请重新输入",
}


def _ensure_sqlite_parent_dir(url: str) -> None:
    raw = url.strip()
    if raw.startswith("sqlite+aiosqlite:///"):
        dsn = raw[len("sqlite+aiosqlite:///") :]
    elif raw.startswith("sqlite:///"):
        dsn = raw[len("sqlite:///") :]
    else:
        return
    if not dsn or dsn == ":memory:" or "mode=memory" in dsn or dsn.startswith("file:"):
        return
    Path(dsn).expanduser().parent.mkdir(parents=True, exist_ok=True)


async def has_active_admin(db: DatabaseAdapter) -> bool:
    row = await db.fetch_one(
        "SELECT id FROM users WHERE role = ? AND is_active = 1 AND is_banned = 0 "
        "AND account_state = 'active' LIMIT 1",
        {"role": Role.ADMIN.value},
    )
    return row is not None


def _hint(exc: AuthError) -> str:
    return _ERROR_HINTS.get(exc.code, exc.code)


def _prompt_field(
    label: str,
    *,
    default: str,
    validator: Callable[[str], str],
    input_fn: Callable[[str], str],
) -> str:
    while True:
        raw = input_fn(f"{label} [{default}]: ").strip() or default
        try:
            return validator(raw)
        except AuthError as exc:
            print(f"  ! {_hint(exc)}")


def _prompt_password(
    *,
    password_fn: Callable[[str], str],
) -> str:
    while True:
        pwd = password_fn("管理员密码 (至少8位，需含字母和数字): ")
        try:
            validate_password(pwd)
        except AuthError as exc:
            print(f"  ! {_hint(exc)}")
            continue
        confirm = password_fn("确认管理员密码: ")
        try:
            validate_password_confirm(pwd, confirm)
        except AuthError as exc:
            print(f"  ! {_hint(exc)}")
            continue
        return pwd


async def ensure_initial_admin(
    *,
    interactive: bool | None = None,
    quiet_if_exists: bool = False,
    input_fn: Callable[[str], str] = input,
    password_fn: Callable[[str], str] = getpass.getpass,
) -> str:
    """Return 'exists', 'created', 'skipped_noninteractive', or 'cancelled'."""
    settings = load_settings()
    _ensure_sqlite_parent_dir(settings.database.url)
    db = build_database_adapter(settings.database.url)
    await db.connect()
    try:
        await MigrationManager(db).upgrade()
        if await has_active_admin(db):
            if not quiet_if_exists:
                print("[atlas] 已存在可用管理员账号，无需重复初始化。")
            return "exists"

        is_tty = sys.stdin.isatty() if interactive is None else interactive
        if not is_tty:
            print(
                "[atlas] 未检测到管理员账号（当前非交互终端，已跳过创建；"
                "请在终端运行 python scripts/ensure_admin.py）"
            )
            return "skipped_noninteractive"

        users = UserRepository(db)
        sessions = AuthSessionRepository(db)
        auth = AuthService(
            users=users,
            sessions=sessions,
            hasher=Pbkdf2PasswordHasher(iterations=settings.auth.pbkdf2_iterations),
            session_ttl_hours=settings.auth.session_ttl_hours,
        )

        print("\n[atlas] 检测到当前数据库尚无管理员账号，请创建初始管理员（Ctrl+C 可跳过）：")
        while True:
            try:
                username = _prompt_field(
                    "管理员用户名 (3-11位字母开头)",
                    default="admin",
                    validator=normalize_username,
                    input_fn=input_fn,
                )
                email = _prompt_field(
                    "管理员邮箱",
                    default=f"{username}@atlas.local",
                    validator=normalize_email,
                    input_fn=input_fn,
                )
                nickname = _prompt_field(
                    "管理员昵称",
                    default=username.capitalize(),
                    validator=normalize_nickname,
                    input_fn=input_fn,
                )
                password = _prompt_password(password_fn=password_fn)
            except (KeyboardInterrupt, EOFError):
                print("\n[atlas] 已跳过管理员初始化，可稍后运行 python scripts/ensure_admin.py")
                return "cancelled"

            try:
                created = await auth.register(
                    username=username,
                    email=email,
                    password=password,
                    nickname=nickname,
                    role=Role.ADMIN,
                    email_verified=True,
                )
            except AuthError as exc:
                print(f"  ! 创建失败：{_hint(exc)}，请重新输入\n")
                continue

            print(f"[atlas] ✓ 已创建初始管理员账号: {created.username} ({created.email})\n")
            return "created"
    finally:
        await db.disconnect()


def main() -> int:
    quiet_if_exists = "--quiet-if-exists" in sys.argv[1:]
    try:
        asyncio.run(ensure_initial_admin(quiet_if_exists=quiet_if_exists))
    except Exception as exc:  # noqa: BLE001
        print(f"[atlas] 检查/初始化管理员账号时出错: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
