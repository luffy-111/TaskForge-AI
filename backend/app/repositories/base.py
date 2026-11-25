"""Repository base classes."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession


class BaseRepository:
    """Common session holder. user_id is used by user-scoped repositories."""

    def __init__(self, session: AsyncSession, user_id: uuid.UUID | None = None) -> None:
        self.session = session
        self.user_id = user_id
