from datetime import datetime, timezone
import os
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
from sqlalchemy.orm import Session
from .database import Base, engine, get_db
from .models import Pick
from .schemas import PickCreate, PickRead, SettleRequest, STAKE_BY_TIER

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Edgewise Picks API", version="0.1.0")

# Restrict browser access to the published app and local development.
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
