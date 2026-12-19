from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

Tier = Literal["Lean", "Strong", "Elite"]
Result = Literal["win", "loss", "push"]
STAKE_BY_TIER = {"Lean": 10.0, "Strong": 20.0, "Elite": 30.0}


class PickCreate(BaseModel):
    event: str = Field(min_length=1, max_length=200)
    sport: str = Field(min_length=1, max_length=80)
    market: str = Field(min_length=1, max_length=120)
    selection: str = Field(min_length=1, max_length=200)
    odds_american: int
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
    tier: str
    stake: float
    event_start_at: datetime
    created_at: datetime
    result: str
    settled_at: datetime | None


class SettleRequest(BaseModel):
    result: Result
