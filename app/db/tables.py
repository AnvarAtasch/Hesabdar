from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Shop(Base):
    __tablename__ = "shops"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    timezone: Mapped[str] = mapped_column(Text, server_default="Asia/Baku")
    currency: Mapped[str] = mapped_column(String(3), server_default="AZN")
    default_due_days: Mapped[int] = mapped_column(Integer, server_default="30")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id"))
    tg_user_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    role: Mapped[str] = mapped_column(String(10), server_default="owner")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("role IN ('owner', 'staff')", name="users_role_check"),
        UniqueConstraint("shop_id", "id", name="users_shop_id_id_key"),
    )


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id"))
    name: Mapped[str] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text, nullable=True)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_customers_shop", "shop_id"),
        UniqueConstraint("shop_id", "id", name="customers_shop_id_id_key"),
    )


class Entry(Base):
    """Append-only ledger. Database triggers reject UPDATE, DELETE and TRUNCATE, and any
    reversal that does not match its original (shop, customer, kind, amount)."""

    __tablename__ = "entries"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id"))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    kind: Mapped[str] = mapped_column(String(10))
    amount_qepik: Mapped[int] = mapped_column(BigInteger)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reverses_id: Mapped[int | None] = mapped_column(
        ForeignKey("entries.id"), nullable=True, unique=True
    )
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    intent_id: Mapped[str | None] = mapped_column(Text, nullable=True)  # confirmation card id
    # time of the insert itself (now() would be the transaction's start)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["shop_id", "customer_id"], ["customers.shop_id", "customers.id"],
            name="entries_customer_same_shop",
        ),
        ForeignKeyConstraint(
            ["shop_id", "created_by"], ["users.shop_id", "users.id"], name="entries_actor_same_shop"
        ),
        UniqueConstraint("shop_id", "intent_id", name="entries_intent_unique"),
        CheckConstraint("length(intent_id) <= 64", name="entries_intent_len"),
        CheckConstraint("kind IN ('debt', 'payment', 'reversal')", name="entries_kind_check"),
        CheckConstraint("amount_qepik > 0", name="entries_amount_positive"),
        CheckConstraint("(kind = 'debt') = (due_date IS NOT NULL)", name="entries_due_only_debt"),
        CheckConstraint(
            "(kind = 'reversal') = (reverses_id IS NOT NULL)", name="entries_reversal_target"
        ),
        Index("ix_entries_shop_customer", "shop_id", "customer_id", "created_at"),
    )
