from collections.abc import Generator
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker, Session
from app.config import settings

engine = create_engine(
    settings.SQLALCHEMY_DATABASE_URI,
    pool_pre_ping=True,       # Verifies connection liveness prior to checkout
    pool_size=5,              # Conservative pool sizing suitable for local 16GB host
    max_overflow=10,
    connect_args={
        "connect_timeout": 5  # 5-second connection timeout to avoid hanging threads
    }
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding an isolated database session with automatic cleanup."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
