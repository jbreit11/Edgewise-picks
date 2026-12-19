from datetime import datetime, timezone
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Tier = Literal["Lean", "Strong", "Elite"]
Result = Literal["win", "loss", "push"]
ParlayCategory = Literal["favorites", "underdogs"]
STAKE_BY_TIER = {"Lean": 10.0, "Strong": 20.0, "Elite": 30.0}


class PickCreate(BaseModel):
    event: str = Field(min_length=1, max_length=200)
    sport: str = Field(min_length=1, max_length=80)
    market: str = Field(min_length=1, max_length=120)
    selection: str = Field(min_length=1, max_length=200)
    odds_american: int
    line_value: float | None = None
    tier: Tier
    event_start_at: datetime

    @field_validator("odds_american")
    @classmethod
    def valid_american_odds(cls, value: int) -> int:
        if value == 0 or abs(value) < 100 or abs(value) > 100000:
            raise ValueError("American odds must be at least +100 or -100.")
        return value


class PickRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    event: str
    sport: str
    market: str
    selection: str
    odds_american: int
    line_value: float | None
    tier: str
    stake: float
    event_start_at: datetime
    created_at: datetime
    result: str
    settled_at: datetime | None


class SettleRequest(BaseModel):
    result: Result


class MoneylineLegCreate(BaseModel):
    event: str = Field(min_length=1, max_length=200)
    sport: str = Field(min_length=1, max_length=80)
    selection: str = Field(min_length=1, max_length=200)
    odds_american: int
    event_start_at: datetime

    @field_validator("event_start_at")
    @classmethod
    def require_timezone_aware_event_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Event start time must include a timezone offset.")
        return value.astimezone(timezone.utc)

    @field_validator("odds_american")
    @classmethod
    def valid_american_odds(cls, value: int) -> int:
        if value == 0 or abs(value) < 100 or abs(value) > 100000:
            raise ValueError("American odds must be at least +100 or -100.")
        return value


class MoneylineParlayCreate(BaseModel):
    category: ParlayCategory
    stake: float = Field(gt=0, le=100000)
    legs: list[MoneylineLegCreate]

    @model_validator(mode="after")
    def validate_category_and_leg_count(self):
        minimum, maximum = (1, 10) if self.category == "favorites" else (1, 3)
        if not minimum <= len(self.legs) <= maximum:
            raise ValueError(f"{self.category.title()} parlays require {minimum} to {maximum} legs.")
        if self.category == "favorites" and any(leg.odds_american >= 0 for leg in self.legs):
            raise ValueError("Every Favorites leg must have negative American odds.")
        if self.category == "underdogs" and any(leg.odds_american <= 0 for leg in self.legs):
            raise ValueError("Every Underdogs leg must have positive American odds.")
        event_keys = [" ".join(leg.event.split()).casefold() for leg in self.legs]
        if len(event_keys) != len(set(event_keys)):
            raise ValueError("A moneyline parlay can include only one leg per event; same-game outcomes are correlated and cannot be priced by multiplying independent odds.")
        return self


class MoneylineLegRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    event: str
    sport: str
    selection: str
    odds_american: int


class MoneylineParlayRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    category: str
    stake: float
    combined_odds_american: int
    event_start_at: datetime
    created_at: datetime
    result: str
    settled_at: datetime | None
    legs: list[MoneylineLegRead]


class HistoricalMoneylineOutcomeCreate(BaseModel):
    event_key: str = Field(min_length=1, max_length=160)
    sport: str = Field(min_length=1, max_length=80)
    league: str = Field(default="", max_length=100)
    event_start_at: datetime
    selection: str = Field(min_length=1, max_length=200)
    odds_american: int
    result: Literal["win", "loss", "push"]
    bookmaker: str = Field(default="", max_length=100)
    is_closing_line: bool = True

    @field_validator("odds_american")
    @classmethod
    def valid_historical_odds(cls, value: int) -> int:
        if value == 0 or abs(value) < 100 or abs(value) > 100000:
            raise ValueError("American odds must be at least +100 or -100.")
        return value


class HistoricalMoneylineImport(BaseModel):
    outcomes: list[HistoricalMoneylineOutcomeCreate] = Field(min_length=1, max_length=5000)


class OddsBandSummary(BaseModel):
    odds_band: str
    bets_tested: int
    wins: int
    losses: int
    pushes: int
    win_rate_percent: float
    net_profit: float
    roi_percent: float


class BacktestSummary(BaseModel):
    category: ParlayCategory
    legs: int = Field(ge=1, le=10)
    sport: str | None = None
    start_date: str
    end_date: str
    combinations_tested: int
    wins: int
    losses: int
    pushes: int
    win_rate_percent: float
    stake_per_parlay: float
    total_staked: float
    net_profit: float
    roi_percent: float
    synchronized_odds_verified: bool
    rows_skipped_unknown_bookmaker: int
    data_note: str


MarketType = Literal["moneyline", "spread", "total", "player_prop"]


class HistoricalMarketOutcomeCreate(BaseModel):
    event_key: str = Field(min_length=1, max_length=160)
    sport: str = Field(min_length=1, max_length=80)
    league: str = Field(default="", max_length=100)
    event_start_at: datetime
    market_type: MarketType
    market_name: str = Field(min_length=1, max_length=120)
    selection: str = Field(min_length=1, max_length=200)
    line_value: float | None = None
    odds_american: int
    result: Result
    bookmaker: str = Field(default="", max_length=100)
    is_closing_line: bool = True

    @field_validator("event_start_at")
    @classmethod
    def require_timezone_aware_event_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Event start time must include a timezone offset.")
        return value.astimezone(timezone.utc)

    @field_validator("odds_american")
    @classmethod
    def valid_market_odds(cls, value: int) -> int:
        if value == 0 or abs(value) < 100 or abs(value) > 100000:
            raise ValueError("American odds must be at least +100 or -100.")
        return value


class HistoricalMarketImport(BaseModel):
    outcomes: list[HistoricalMarketOutcomeCreate] = Field(min_length=1, max_length=5000)


class BacktestGroupSummary(BaseModel):
    name: str
    bets_tested: int
    wins: int
    losses: int
    pushes: int
    win_rate_percent: float
    net_profit: float
    roi_percent: float


class TierStakeSummary(BaseModel):
    tier: Tier
    stake_per_bet: float
    total_staked: float
    net_profit: float
    roi_percent: float
    win_rate_percent: float


class StraightBacktestSummary(BaseModel):
    market_type: MarketType | None
    sport: str | None
    league: str | None
    bookmaker: str | None
    market_name: str | None
    start_date: str
    end_date: str
    bets_tested: int
    unique_events_tested: int
    wins: int
    losses: int
    pushes: int
    win_rate_percent: float
    win_rate_95_ci_low_percent: float
    win_rate_95_ci_high_percent: float
    total_staked: float
    net_profit: float
    roi_percent: float
    odds_band_breakdown: list[OddsBandSummary]
    sport_breakdown: list[BacktestGroupSummary]
    league_breakdown: list[BacktestGroupSummary]
    market_breakdown: list[BacktestGroupSummary]
    bookmaker_breakdown: list[BacktestGroupSummary]
    tier_stake_breakdown: list[TierStakeSummary]
    data_note: str


class OddsSnapshotCreate(BaseModel):
    bookmaker: str = Field(min_length=1, max_length=100)
    source: str = Field(default="", max_length=100)
    odds_american: int
    line_value: float | None = None
    snapshot_type: Literal["opening", "update", "closing"] = "update"
    observed_at: datetime

    @field_validator("odds_american")
    @classmethod
    def valid_snapshot_odds(cls, value: int) -> int:
        if value == 0 or abs(value) < 100 or abs(value) > 100000:
            raise ValueError("American odds must be at least +100 or -100.")
        return value


class OddsSnapshotRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    pick_id: int
    bookmaker: str
    source: str
    odds_american: int
    line_value: float | None
    snapshot_type: str
    observed_at: datetime


class ClosingLineValueSummary(BaseModel):
    pick_id: int
    entry_odds_american: int
    entry_implied_probability_percent: float
    closing_snapshots: list[dict]
    note: str



class DataObservationCreate(BaseModel):
    sport: str = Field(min_length=2, max_length=80)
    league: str = Field(default="", max_length=100)
    event_key: str = Field(default="", max_length=180)
    event_start_at: datetime | None = None
    entity_type: Literal["event", "team", "player", "venue"] 
    entity_id: str = Field(min_length=1, max_length=180)
    entity_name: str = Field(default="", max_length=180)
    metric: str = Field(min_length=1, max_length=120)
    value_number: float | None = None
    value_text: str | None = Field(default=None, max_length=500)
    unit: str = Field(default="", max_length=40)
    source: str = Field(min_length=1, max_length=100)
    source_record_id: str = Field(min_length=1, max_length=180)
    observed_at: datetime
    context: dict = Field(default_factory=dict)

    @field_validator("observed_at", "event_start_at")
    @classmethod
    def require_timezone_aware_observation_times(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Observation timestamps must include a timezone offset.")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def require_a_value(self):
        if self.value_number is None and self.value_text is None:
            raise ValueError("Each observation must include value_number or value_text.")
        return self


class DataObservationImport(BaseModel):
    observations: list[DataObservationCreate] = Field(min_length=1, max_length=5000)


class DataObservationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    sport: str
    league: str
    event_key: str
    event_start_at: datetime | None
    entity_type: str
    entity_id: str
    entity_name: str
    metric: str
    value_number: float | None
    value_text: str | None
    unit: str
    source: str
    source_record_id: str
    observed_at: datetime
    context: dict
