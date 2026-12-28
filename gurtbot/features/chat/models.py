from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Identity, Index, true
from sqlalchemy.orm import Mapped, mapped_column

from gurtbot.core.database import Base


class ChatServer(Base):
    __tablename__ = "chat_servers"

    server_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    is_on: Mapped[bool] = mapped_column(default=True, server_default=true())


class ChatChannel(Base):
    __tablename__ = "chat_channels"

    server_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    channel_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    is_on: Mapped[bool] = mapped_column(default=True, server_default=true())
    # Someone asked for silence.
    quiet_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    quieted_by: Mapped[int | None] = mapped_column(BigInteger)
    # A conversation turned serious.
    serious_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ChatOptOut(Base):
    """Someone whose messages are never sent to the AI."""

    __tablename__ = "chat_opt_outs"

    server_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    person_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)


class ChatCall(Base):
    """A request to the AI, kept for the limits and the budget."""

    __tablename__ = "chat_calls"
    __table_args__ = (
        Index("ix_chat_calls_server_id_called_at", "server_id", "called_at"),
        Index("ix_chat_calls_called_at", "called_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    server_id: Mapped[int] = mapped_column(BigInteger)
    person_id: Mapped[int] = mapped_column(BigInteger)
    called_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Whether someone was talking to Gurt, instead of Gurt joining in by itself.
    is_invited: Mapped[bool] = mapped_column(default=True, server_default=true())
    # Whether it still counts towards the reply limits. The cost always counts.
    is_counted: Mapped[bool] = mapped_column(default=True, server_default=true())
    # In billionths of a dollar.
    cost: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class ChatOnlineTime(Base):
    """A time in which Gurt may join chats without being pinged."""

    __tablename__ = "chat_online_times"

    server_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ChatPersonality(Base):
    """A version of a server's personality. The newest one is used."""

    __tablename__ = "chat_personalities"
    __table_args__ = (Index("ix_chat_personalities_server_id", "server_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    server_id: Mapped[int] = mapped_column(BigInteger)
    # Empty means the default, which can change with a new release.
    text: Mapped[str | None]
    changed_by: Mapped[int] = mapped_column(BigInteger)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
