"""Storage backends. Use `open_store(settings)` to get the right one."""
from __future__ import annotations

from .base import Row, Store, Where


def open_store(settings) -> Store:
    if settings.mode == "supabase":
        from .supabase import SupabaseStore
        return SupabaseStore(settings)
    from .local import LocalStore
    return LocalStore(settings)


__all__ = ["Row", "Store", "Where", "open_store"]
