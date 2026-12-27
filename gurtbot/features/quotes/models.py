from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from gurtbot.core.database import Base


class Quote(Base):
    __tablename__ = "quotes"
    __table_args__ = (
        UniqueConstraint("server_id", "message_id"),
        Index("ix_quotes_server_id_saver_id_saved_at", "server_id", "saver_id", "saved_at"),
    )

    server_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str]
    person_id: Mapped[int] = mapped_column(BigInteger)
    saver_id: Mapped[int] = mapped_column(BigInteger)
    said_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Empty for quotes that were typed in rather than saved from a message.
    channel_id: Mapped[int | None] = mapped_column(BigInteger)
    message_id: Mapped[int | None] = mapped_column(BigInteger)


class QuoteServer(Base):
    __tablename__ = "quote_servers"

    server_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    # Kept here because the highest existing number drops when a quote is deleted.
    last_number: Mapped[int] = mapped_column(default=0, server_default="0")
    # Empty means the default limit; 0 means no limit.
    daily_limit: Mapped[int | None]
    monthly_limit: Mapped[int | None]
    usage_reset_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class QuoteUsageReset(Base):
    __tablename__ = "quote_usage_resets"

    server_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    saver_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    reset_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
