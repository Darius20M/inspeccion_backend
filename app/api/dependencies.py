from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthRejected
from app.db.session import get_engine


async def database_session() -> AsyncIterator[AsyncSession]:
    async with AsyncSession(get_engine(), expire_on_commit=False) as session:
        try:
            yield session
        except AuthRejected:
            await session.commit()
            raise
        else:
            await session.commit()


Database = Annotated[AsyncSession, Depends(database_session, scope="function")]
