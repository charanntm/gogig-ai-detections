"""SQLAlchemy engine/session, mirroring gogig-detections' db/__init__.py so
this service's DB_URL and pooling knobs behave the same way.
"""
from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import settings

engine = create_engine(
    settings.db_url,
    pool_pre_ping=True,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def new_session() -> Session:
    """For code that isn't a FastAPI request dependency — the background
    task that runs after the request's own session has already closed."""
    return SessionLocal()
