"""Object-store adapters: local FS / S3-compatible / config-driven router."""

from core.providers.object_store_clients.local import LocalObjectStore
from core.providers.object_store_clients.router import RoutedObjectStore
from core.providers.object_store_clients.s3 import S3ObjectStore

__all__ = [
    "LocalObjectStore",
    "RoutedObjectStore",
    "S3ObjectStore",
]
