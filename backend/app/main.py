from datetime import datetime, timezone
import os
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from .database import Base, engine, get_db
from .models import MoneylineParlay, MoneylineParlayLeg, Pick
from .schemas import (
    MoneylineParlayCreate, MoneylineParlayRead, PickCreate, PickRead,
    SettleRequest, STAKE_BY_TIER,
)

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Edgewise Picks API", version="0.2.0")

allowed_origins = [
    origin.strip()
    for origin in os.getenv(
        "FRONTEND_ORIGINS",
        "https://jbreit11.github.io,http://localhost:5173",
    ).split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def decimal_odds(american: int) -> float:
    return 1 + (american / 100 if american > 0 else 100 / abs(american))


def combined_american_odds(legs) -> int:
    combined_decimal = 1.0
    for leg in legs:
        combined_decimal *= decimal_odds(leg.odds_american)
    if combined_decimal >= 2:
        return round((combined_decimal - 1) * 100)
    return round(-100 / (combined_decimal - 1))


@app.get("/health")
def health():
    return {"status": "ok", "service": "edgewise-api"}


@app.post("/api/picks", response_model=PickRead, status_code=status.HTTP_201_CREATED)
def create_pick(payload: PickCreate, db: Session = Depends(get_db)):
    if as_utc(payload.event_start_at) <= datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Picks must be recorded before the event starts.")
    pick = Pick(
        event=payload.event.strip(),
        sport=payload.sport.strip(),
        market=payload.market.strip(),
        selection=payload.selection.strip(),
        odds_american=payload.odds_american,
        tier=payload.tier,
        stake=STAKE_BY_TIER[payload.tier],
        event_start_at=payload.event_start_at,
    )
    db.add(pick)
    db.commit()
    db.refresh(pick)
    return pick


@app.get("/api/picks", response_model=list[PickRead])
def list_picks(db: Session = Depends(get_db)):
    return list(db.scalars(select(Pick).order_by(Pick.created_at.desc())).all())


@app.post("/api/picks/{pick_id}/settle", response_model=PickRead)
def settle_pick(pick_id: int, payload: SettleRequest, db: Session = Depends(get_db)):
    pick = db.get(Pick, pick_id)
    if pick is None:
        raise HTTPException(status_code=404, detail="Pick not found.")
    if pick.result != "pending":
        raise HTTPException(status_code=409, detail="This pick has already been settled.")
    if as_utc(pick.event_start_at) > datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="A pick cannot be settled before its event starts.")
    pick.result = payload.result
    pick.settled_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(pick)
    return pick


@app.post(
    "/api/parlays/moneyline",
    response_model=MoneylineParlayRead,
    status_code=status.HTTP_201_CREATED,
)
def create_moneyline_parlay(payload: MoneylineParlayCreate, db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    if any(as_utc(leg.event_start_at) <= now for leg in payload.legs):
        raise HTTPException(status_code=400, detail="Every parlay leg must be recorded before its event starts.")
    parlay = MoneylineParlay(
        category=payload.category,
        stake=payload.stake,
        combined_odds_american=combined_american_odds(payload.legs),
        event_start_at=max(payload.legs, key=lambda leg: as_utc(leg.event_start_at)).event_start_at,
        legs=[
            MoneylineParlayLeg(
                event=leg.event.strip(),
                sport=leg.sport.strip(),
                selection=leg.selection.strip(),
                odds_american=leg.odds_american,
            )
            for leg in payload.legs
        ],
    )
    db.add(parlay)
    db.commit()
    db.refresh(parlay)
    return parlay


@app.get("/api/parlays/moneyline", response_model=list[MoneylineParlayRead])
def list_moneyline_parlays(db: Session = Depends(get_db)):
    statement = (
        select(MoneylineParlay)
        .options(selectinload(MoneylineParlay.legs))
        .order_by(MoneylineParlay.created_at.desc())
    )
    return list(db.scalars(statement).all())


@app.post("/api/parlays/moneyline/{parlay_id}/settle", response_model=MoneylineParlayRead)
def settle_moneyline_parlay(
    parlay_id: int,
    payload: SettleRequest,
    db: Session = Depends(get_db),
):
    statement = (
        select(MoneylineParlay)
        .options(selectinload(MoneylineParlay.legs))
        .where(MoneylineParlay.id == parlay_id)
    )
    parlay = db.scalar(statement)
    if parlay is None:
        raise HTTPException(status_code=404, detail="Moneyline parlay not found.")
    if parlay.result != "pending":
        raise HTTPException(status_code=409, detail="This parlay has already been settled.")
    if as_utc(parlay.event_start_at) > datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Wait until every parlay event has started before entering a result.")
    parlay.result = payload.result
    parlay.settled_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(parlay)
    return parlay
