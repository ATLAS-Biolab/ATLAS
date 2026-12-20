"""Authentication domain."""

from core.auth.errors import AuthError
from core.auth.models import AuthIdentity, PermissionRequest, PermissionValue, Role, User
from core.auth.password import Pbkdf2PasswordHasher
from core.auth.permissions import PermissionManager
from core.auth.repository import (
    AuthIdentityRepository,
    AuthSessionRepository,
    UserRepository,
)
from core.auth.service import AuthService

__all__ = [
    "AuthError",
    "AuthIdentity",
    "AuthIdentityRepository",
    "AuthService",
    "AuthSessionRepository",
    "Pbkdf2PasswordHasher",
    "PermissionManager",
    "PermissionRequest",
    "PermissionValue",
    "Role",
    "User",
    "UserRepository",
]
