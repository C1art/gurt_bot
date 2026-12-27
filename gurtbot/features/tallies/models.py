from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKeyConstraint, Identity, Index
from sqlalchemy.orm import Mapped, mapped_column

from gurtbot.core.database import Base


class Tally(Base):
    __tablename__ = "tallies"

    server_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    # Not just the number of bumps: tallies can start above 0 and be corrected.
    count: Mapped[int]
    creator_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TallyBump(Base):
    __tablename__ = "tally_bumps"
    __table_args__ = (
        ForeignKeyConstraint(
            ["server_id", "tally_number"],
            ["tallies.server_id", "tallies.number"],
            ondelete="CASCADE",
        ),
        Index(
            "ix_tally_bumps_server_id_tally_number_bumped_at",
            "server_id",
            "tally_number",
            "bumped_at",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    server_id: Mapped[int] = mapped_column(BigInteger)
    tally_number: Mapped[int]
    person_id: Mapped[int] = mapped_column(BigInteger)
    bumped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TallyPost(Base):
    """A public message that shows a tally and is updated when the tally changes."""

    __tablename__ = "tally_posts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["server_id", "tally_number"],
            ["tallies.server_id", "tallies.number"],
            ondelete="CASCADE",
        ),
        Index("ix_tally_posts_server_id_tally_number", "server_id", "tally_number"),
    )

    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    channel_id: Mapped[int] = mapped_column(BigInteger)
    server_id: Mapped[int] = mapped_column(BigInteger)
    tally_number: Mapped[int]
    used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TallyServer(Base):
    __tablename__ = "tally_servers"

    server_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    # Kept here because the highest existing number drops when a tally is deleted.
    last_number: Mapped[int] = mapped_column(default=0, server_default="0")
    # Empty means the default cooldown; 0 means no cooldown.
    cooldown_minutes: Mapped[int | None]
