from datetime import datetime, timezone
from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, JSON, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .database import Base


def utc_now():
    return datetime.now(timezone.utc)


class Pick(Base):
    __tablename__ = "picks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    event: Mapped[str] = mapped_column(String(200), nullable=False)
    sport: Mapped[str] = mapped_column(String(80), nullable=False)
    market: Mapped[str] = mapped_column(String(120), nullable=False)
    selection: Mapped[str] = mapped_column(String(200), nullable=False)
    odds_american: Mapped[int] = mapped_column(Integer, nullable=False)
    line_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    tier: Mapped[str] = mapped_column(String(20), nullable=False)
    stake: Mapped[float] = mapped_column(Float, nullable=False)
    event_start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    result: Mapped[str] = mapped_column(String(10), default="pending", nullable=False)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MoneylineParlay(Base):
    __tablename__ = "moneyline_parlays"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    category: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    stake: Mapped[float] = mapped_column(Float, nullable=False)
    combined_odds_american: Mapped[int] = mapped_column(Integer, nullable=False)
    event_start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    result: Mapped[str] = mapped_column(String(10), default="pending", nullable=False)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    legs: Mapped[list["MoneylineParlayLeg"]] = relationship(
        back_populates="parlay", cascade="all, delete-orphan"
    )


class MoneylineParlayLeg(Base):
    __tablename__ = "moneyline_parlay_legs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    parlay_id: Mapped[int] = mapped_column(ForeignKey("moneyline_parlays.id"), nullable=False)
    event: Mapped[str] = mapped_column(String(200), nullable=False)
    sport: Mapped[str] = mapped_column(String(80), nullable=False)
    selection: Mapped[str] = mapped_column(String(200), nullable=False)
    odds_american: Mapped[int] = mapped_column(Integer, nullable=False)
    parlay: Mapped["MoneylineParlay"] = relationship(back_populates="legs")


class HistoricalMoneylineOutcome(Base):
    __tablename__ = "historical_moneyline_outcomes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    event_key: Mapped[str] = mapped_column(String(160), index=True, nullable=False)
    sport: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    league: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    event_start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    selection: Mapped[str] = mapped_column(String(200), nullable=False)
    odds_american: Mapped[int] = mapped_column(Integer, nullable=False)
    result: Mapped[str] = mapped_column(String(10), nullable=False)
    bookmaker: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    is_closing_line: Mapped[bool] = mapped_column(default=True, nullable=False)


class HistoricalMarketOutcome(Base):
    __tablename__ = "historical_market_outcomes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    event_key: Mapped[str] = mapped_column(String(160), index=True, nullable=False)
    sport: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    league: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    event_start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    market_type: Mapped[str] = mapped_column(String(30), index=True, nullable=False)
    market_name: Mapped[str] = mapped_column(String(120), nullable=False)
    selection: Mapped[str] = mapped_column(String(200), nullable=False)
    line_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    odds_american: Mapped[int] = mapped_column(Integer, nullable=False)
    result: Mapped[str] = mapped_column(String(10), nullable=False)
    bookmaker: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    is_closing_line: Mapped[bool] = mapped_column(default=True, nullable=False)
    price_basis: Mapped[str] = mapped_column(String(40), default="verified_closing_line", nullable=False)


class PickOddsSnapshot(Base):
    __tablename__ = "pick_odds_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    pick_id: Mapped[int] = mapped_column(ForeignKey("picks.id"), index=True, nullable=False)
    bookmaker: Mapped[str] = mapped_column(String(100), nullable=False)
    source: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    odds_american: Mapped[int] = mapped_column(Integer, nullable=False)
    line_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    snapshot_type: Mapped[str] = mapped_column(String(20), default="update", nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)



class MarketOddsSnapshot(Base):
    """Latest source-attributed bookmaker price for a specific event market."""
    __tablename__ = "market_odds_snapshots"
    __table_args__ = (
        Index("ix_market_odds_event", "event_key", "market_type", "market_name", "observed_at"),
        Index("ix_market_odds_lookup", "sport", "bookmaker", "observed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    event_key: Mapped[str] = mapped_column(String(180), index=True, nullable=False)
    sport: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    league: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    event_start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    market_type: Mapped[str] = mapped_column(String(30), index=True, nullable=False)
    market_name: Mapped[str] = mapped_column(String(120), nullable=False)
    selection: Mapped[str] = mapped_column(String(200), nullable=False)
    line_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    odds_american: Mapped[int] = mapped_column(Integer, nullable=False)
    bookmaker: Mapped[str] = mapped_column(String(100), nullable=False)
    source: Mapped[str] = mapped_column(String(100), default="espn", nullable=False)
    source_record_id: Mapped[str] = mapped_column(String(180), nullable=False)
    snapshot_type: Mapped[str] = mapped_column(String(20), default="update", nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)


class DataObservation(Base):
    """Normalized, source-attributed observation used by future prediction features."""
    __tablename__ = "data_observations"
    __table_args__ = (
        Index("ix_observation_lookup", "sport", "entity_type", "entity_id", "metric", "observed_at"),
        Index("ix_observation_event", "event_key", "event_start_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    sport: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    league: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    event_key: Mapped[str] = mapped_column(String(180), default="", index=True, nullable=False)
    event_start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    entity_type: Mapped[str] = mapped_column(String(30), index=True, nullable=False)
    entity_id: Mapped[str] = mapped_column(String(180), index=True, nullable=False)
    entity_name: Mapped[str] = mapped_column(String(180), default="", nullable=False)
    metric: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    value_number: Mapped[float | None] = mapped_column(Float, nullable=True)
    value_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    unit: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    source: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    source_record_id: Mapped[str] = mapped_column(String(180), default="", nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    context: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
