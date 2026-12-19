from datetime import datetime, timedelta, timezone
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app

test_engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
Base.metadata.create_all(bind=test_engine)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = override_get_db
client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_database():
    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.create_all(bind=test_engine)
    yield


def sample_pick(**overrides):
    data = {
        "event": "Home vs Away",
        "sport": "Basketball",
        "market": "Moneyline",
        "selection": "Home",
        "odds_american": -110,
        "tier": "Strong",
        "event_start_at": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
    }
    data.update(overrides)
    return data


def test_health_check():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_create_pick_uses_fixed_tier_stake():
    response = client.post("/api/picks", json=sample_pick())
    assert response.status_code == 201
    assert response.json()["stake"] == 20.0
    assert response.json()["result"] == "pending"


def test_rejects_pick_after_event_start():
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    response = client.post("/api/picks", json=sample_pick(event_start_at=past))
    assert response.status_code == 400


def test_rejects_invalid_american_odds():
    response = client.post("/api/picks", json=sample_pick(odds_american=0))
    assert response.status_code == 422


def test_cannot_settle_before_event_start_or_twice():
    response = client.post("/api/picks", json=sample_pick())
    pick_id = response.json()["id"]
    early = client.post(f"/api/picks/{pick_id}/settle", json={"result": "win"})
    assert early.status_code == 400

    from app.models import Pick
    db = TestingSessionLocal()
    pick = db.get(Pick, pick_id)
    pick.event_start_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    db.close()

    settled = client.post(f"/api/picks/{pick_id}/settle", json={"result": "win"})
    assert settled.status_code == 200
    duplicate = client.post(f"/api/picks/{pick_id}/settle", json={"result": "loss"})
    assert duplicate.status_code == 409
