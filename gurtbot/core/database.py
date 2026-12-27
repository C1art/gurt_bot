from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from gurtbot.core.config import get_database_url

type Sessions = async_sessionmaker[AsyncSession]


class Base(DeclarativeBase):
    # Alembic can only alter or drop constraints that have predictable names.
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


def create_engine() -> AsyncEngine:
    # Pre-ping replaces connections that died in a database restart.
    return create_async_engine(get_database_url(), pool_pre_ping=True)


def create_sessions(engine: AsyncEngine) -> Sessions:
    # Features return loaded rows after their session has closed.
    return async_sessionmaker(engine, expire_on_commit=False)
