"""Database connection, engine, and session management for DADUS."""
from contextlib import contextmanager
from typing import Generator
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, Session
from app.config.settings import settings
from app.database.models import Base

# Ensure SQLite handles multi-threaded access gracefully for GUI + background tasks
connect_args = {"check_same_thread": False, "timeout": 15.0} if settings.DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(
    settings.DATABASE_URL,
    connect_args=connect_args,
    echo=False
)

@event.listens_for(engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    """Enable Write-Ahead Logging (WAL) and set busy timeout for concurrent threads."""
    if settings.DATABASE_URL.startswith("sqlite"):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=5000")
        except Exception:
            pass
        finally:
            cursor.close()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)

def init_db(target_engine=None) -> None:
    """Initialize database tables and run lightweight migrations."""
    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)
    
    # Lightweight schema migration for SQLite (handles existing installations)
    with eng.connect() as conn:
        try:
            res = conn.exec_driver_sql("PRAGMA table_info(reminders)").fetchall()
            existing_cols = {row[1] for row in res}
            if existing_cols:
                if "recurrence" not in existing_cols:
                    conn.exec_driver_sql("ALTER TABLE reminders ADD COLUMN recurrence VARCHAR(32) DEFAULT 'none'")
                if "last_notified_at" not in existing_cols:
                    conn.exec_driver_sql("ALTER TABLE reminders ADD COLUMN last_notified_at DATETIME")
                conn.commit()
        except Exception:
            pass

        try:
            sess_res = conn.exec_driver_sql("PRAGMA table_info(sessions)").fetchall()
            sess_cols = {row[1] for row in sess_res}
            if sess_cols and "owner_device_id" not in sess_cols:
                conn.exec_driver_sql("ALTER TABLE sessions ADD COLUMN owner_device_id VARCHAR(100)")
                conn.commit()
        except Exception:
            pass

        try:
            dev_res = conn.exec_driver_sql("PRAGMA table_info(paired_devices)").fetchall()
            dev_cols = {row[1] for row in dev_res}
            if dev_cols:
                if "role" not in dev_cols:
                    conn.exec_driver_sql("ALTER TABLE paired_devices ADD COLUMN role VARCHAR(32) NOT NULL DEFAULT 'companion'")
                if "is_revoked" not in dev_cols:
                    conn.exec_driver_sql("ALTER TABLE paired_devices ADD COLUMN is_revoked BOOLEAN NOT NULL DEFAULT 0")
                if "revoked_at" not in dev_cols:
                    conn.exec_driver_sql("ALTER TABLE paired_devices ADD COLUMN revoked_at DATETIME")
                if "token_expires_at" not in dev_cols:
                    conn.exec_driver_sql("ALTER TABLE paired_devices ADD COLUMN token_expires_at DATETIME")
                conn.commit()
        except Exception:
            pass

        try:
            cp_res = conn.exec_driver_sql("PRAGMA table_info(execution_checkpoints)").fetchall()
            cp_cols = {row[1] for row in cp_res}
            if cp_cols:
                if "schema_version" not in cp_cols:
                    conn.exec_driver_sql("ALTER TABLE execution_checkpoints ADD COLUMN schema_version INTEGER NOT NULL DEFAULT 1")
                if "quarantined" not in cp_cols:
                    conn.exec_driver_sql("ALTER TABLE execution_checkpoints ADD COLUMN quarantined BOOLEAN NOT NULL DEFAULT 0")
                if "quarantine_reason" not in cp_cols:
                    conn.exec_driver_sql("ALTER TABLE execution_checkpoints ADD COLUMN quarantine_reason TEXT")
                conn.commit()
        except Exception:
            pass


@contextmanager
def get_db_context() -> Generator[Session, None, None]:
    """Context manager for database sessions in background workers or CLI."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

def get_db() -> Generator[Session, None, None]:
    """Dependency for FastAPI route handlers."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
