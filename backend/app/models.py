import uuid
from datetime import datetime, timedelta

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Identity,
    Index,
    Interval,
    MetaData,
    Text,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {
        int: BigInteger,
        str: Text,
        float: Double,
        datetime: DateTime(timezone=True),
        timedelta: Interval,
    }


def one_of(column: str, *values: str) -> CheckConstraint:
    allowed = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=column)


def id_column() -> Mapped[int]:
    return mapped_column(Identity(), primary_key=True)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("wallet_cents >= 0", name="wallet_cents"),)

    id: Mapped[int] = id_column()
    email: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    wallet_cents: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Plan(Base):
    __tablename__ = "plans"
    __table_args__ = (one_of("kind", "per_ride", "pass"),)

    id: Mapped[int] = id_column()
    name: Mapped[str]
    kind: Mapped[str]
    price_cents: Mapped[int]
    per_minute_cents: Mapped[int] = mapped_column(default=0)
    duration: Mapped[timedelta | None]


class UserPackage(Base):
    __tablename__ = "user_packages"

    id: Mapped[int] = id_column()
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    plan_id: Mapped[int] = mapped_column(ForeignKey("plans.id"))
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime]


class Bike(Base):
    __tablename__ = "bikes"
    __table_args__ = (
        one_of("status", "available", "in_ride", "maintenance"),
        one_of("delivery_mode", "mqtt", "poll", "longpoll"),
        one_of("lock_state", "locked", "unlocked", "offline"),
    )

    id: Mapped[int] = id_column()
    qr_code: Mapped[str] = mapped_column(unique=True)
    lock_id: Mapped[str] = mapped_column(unique=True)
    status: Mapped[str] = mapped_column(default="available")
    delivery_mode: Mapped[str] = mapped_column(default="mqtt")
    lock_state: Mapped[str] = mapped_column(default="locked")
    last_lat: Mapped[float | None]
    last_lon: Mapped[float | None]
    last_fix_at: Mapped[datetime | None]


class Spot(Base):
    __tablename__ = "spots"

    id: Mapped[int] = id_column()
    qr_code: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    lat: Mapped[float]
    lon: Mapped[float]
    occupied_by_bike_id: Mapped[int | None] = mapped_column(ForeignKey("bikes.id"), unique=True)


OPEN_RIDE_STATUSES = ("pending_unlock", "active")


class Ride(Base):
    __tablename__ = "rides"
    __table_args__ = (
        one_of("status", *OPEN_RIDE_STATUSES, "ended", "failed"),
        Index(
            "uq_rides_one_open_per_user",
            "user_id",
            unique=True,
            postgresql_where=text("status IN ('pending_unlock', 'active')"),
        ),
    )

    id: Mapped[int] = id_column()
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    bike_id: Mapped[int] = mapped_column(ForeignKey("bikes.id"))
    status: Mapped[str]
    requested_at: Mapped[datetime]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    end_spot_id: Mapped[int | None] = mapped_column(ForeignKey("spots.id"))
    fare_cents: Mapped[int | None]


class Command(Base):
    __tablename__ = "commands"
    __table_args__ = (
        one_of("type", "UNLOCK", "LOCK", "SIREN_ON", "SIREN_OFF", "LOCK_WHEN_STOPPED", "RELEASE", "CONFIG_UPDATE"),
        one_of("mode", "mqtt", "poll", "longpoll"),
        one_of("ack_status", "ok", "expired", "duplicate", "bad_sig", "rejected_frozen", "rejected"),
    )

    cmd_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    bike_id: Mapped[int] = mapped_column(ForeignKey("bikes.id"))
    ride_id: Mapped[int | None] = mapped_column(ForeignKey("rides.id"))
    type: Mapped[str]
    mode: Mapped[str]
    issued_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    delivered_at: Mapped[datetime | None]
    acked_at: Mapped[datetime | None]
    ack_status: Mapped[str | None]
    lock_ts: Mapped[datetime | None]


class WalletTransaction(Base):
    __tablename__ = "wallet_transactions"
    __table_args__ = (one_of("reason", "topup", "package", "ride"),)

    id: Mapped[int] = id_column()
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    amount_cents: Mapped[int]
    reason: Mapped[str]
    ride_id: Mapped[int | None] = mapped_column(ForeignKey("rides.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
