import uuid
from datetime import datetime, timedelta

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Identity,
    Index,
    Interval,
    MetaData,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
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
    __table_args__ = (CheckConstraint("wallet_cents >= 0", name="wallet_cents"), one_of("role", "rider", "operator"))

    id: Mapped[int] = id_column()
    email: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    wallet_cents: Mapped[int] = mapped_column(default=0)
    role: Mapped[str] = mapped_column(default="rider", server_default="rider")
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
        # frozen: a theft alert is open; the unlock check refuses any status but available.
        one_of("status", "available", "in_ride", "maintenance", "frozen"),
        one_of("delivery_mode", "mqtt", "poll", "longpoll"),
        one_of("lock_state", "locked", "unlocked", "offline"),
        one_of("detection_mode", "edge", "cloud"),
        one_of("detection_rule", "gps_only", "fusion"),
        one_of("siren_health", "ok", "faulty", "tampered", "unknown"),
        CheckConstraint("battery_pct BETWEEN 0 AND 100", name="battery_pct"),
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
    # Theft detection
    detection_mode: Mapped[str] = mapped_column(default="edge", server_default="edge")
    detection_rule: Mapped[str] = mapped_column(default="fusion", server_default="fusion")
    siren_health: Mapped[str] = mapped_column(default="unknown", server_default="unknown")
    battery_pct: Mapped[int | None]
    last_heartbeat_at: Mapped[datetime | None]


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
        # rider: ended at a spot. system_theft: ended by the bike locking after leaving the service area.
        one_of("end_reason", "rider", "system_theft"),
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
    end_reason: Mapped[str | None]
    flagged_for_review: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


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
    # The theft alert a SIREN_ON, SIREN_OFF or RELEASE belongs to.
    alert_id: Mapped[int | None] = mapped_column(ForeignKey("alerts.id"))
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


# --- Theft detection --------------------------------------------------------------------------------

ALERT_TYPES = ("motion_theft", "geofence_exit_parked", "geofence_exit_ride", "contact_lost", "siren_tamper")
OPEN_ALERT_STATUSES = ("open", "silenced")


class Geofence(Base):
    """The service area. One version is active; bikes cache it by version."""

    __tablename__ = "geofences"
    __table_args__ = (
        CheckConstraint("margin_m >= 0", name="margin_m"),
        Index("uq_geofences_one_active", "active", unique=True, postgresql_where=text("active")),
    )

    id: Mapped[int] = id_column()
    version: Mapped[int] = mapped_column(unique=True)
    name: Mapped[str]
    # Corners as [[lat, lon], ...], in order, not closed.
    polygon: Mapped[list[list[float]]] = mapped_column(JSONB)
    margin_m: Mapped[float]
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (
        one_of("type", *ALERT_TYPES),
        one_of("status", *OPEN_ALERT_STATUSES, "resolved", "false_alarm"),
        one_of("decided_on", "edge", "cloud", "backend"),
        # A bike resends an alert until it is acknowledged; its seq makes the resend a no-op.
        UniqueConstraint("bike_id", "seq"),
        Index("ix_alerts_open", "status", postgresql_where=text("status IN ('open', 'silenced')")),
    )

    id: Mapped[int] = id_column()
    bike_id: Mapped[int] = mapped_column(ForeignKey("bikes.id"))
    seq: Mapped[int | None]  # the bike's message seq; None for alerts the backend raises itself
    type: Mapped[str]
    status: Mapped[str] = mapped_column(default="open")
    decided_on: Mapped[str]
    rule: Mapped[str | None]
    ride_id: Mapped[int | None] = mapped_column(ForeignKey("rides.id"))
    detected_at: Mapped[datetime]  # bike's clock
    received_at: Mapped[datetime] = mapped_column(server_default=func.now())
    lat: Mapped[float | None]
    lon: Mapped[float | None]
    distance_m: Mapped[float | None]
    siren_on: Mapped[bool] = mapped_column(Boolean, default=False)
    closed_at: Mapped[datetime | None]
    closed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class AlertPosition(Base):
    """Tracking-mode fixes sent while an alert is open."""

    __tablename__ = "alert_positions"

    id: Mapped[int] = id_column()
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id"), index=True)
    t: Mapped[datetime]
    lat: Mapped[float]
    lon: Mapped[float]
    speed_mps: Mapped[float | None]


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = id_column()
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str]
    alert_id: Mapped[int | None] = mapped_column(ForeignKey("alerts.id"))
    bike_id: Mapped[int | None] = mapped_column(ForeignKey("bikes.id"))
    reason: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
