"""Create the database tables.

Importing this module only defines the init helpers; call :func:`init_db` (or
:func:`init_db_safe`) to create the tables. Models must be imported before
``create_all`` so they are registered on ``Base.metadata``.
"""

from __future__ import annotations

import logging
from pathlib import Path

from app.services.database import Base, engine

logger = logging.getLogger(__name__)

# Repo root (…/app/services/database_init.py -> repo root) for locating alembic.ini.
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _ensure_report_verification_column() -> None:
    """Additively ALTER an existing ``report`` table for the verification column."""
    from sqlalchemy import inspect, text

    try:
        cols = {c["name"] for c in inspect(engine).get_columns("report")}
        if "verification" not in cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE report ADD COLUMN verification JSON"))
    except Exception as exc:
        logger.debug("ALTER TABLE report ADD COLUMN verification skipped: %s", exc)


def _ensure_application_checklist_columns() -> None:
    """Additively ALTER an existing ``application`` table (migration 0006)."""
    from sqlalchemy import inspect, text

    cols = {c["name"] for c in inspect(engine).get_columns("application")}
    false_literal = "FALSE" if engine.dialect.name == "postgresql" else "0"
    with engine.begin() as conn:
        if "confirmed_items" not in cols:
            conn.execute(
                text("ALTER TABLE application ADD COLUMN confirmed_items JSON")
            )
        if "acknowledged_unconfirmed_items" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE application ADD COLUMN acknowledged_unconfirmed_items "
                    f"BOOLEAN NOT NULL DEFAULT {false_literal}"
                )
            )


def _ensure_user_totp_columns() -> None:
    """Additively ALTER an existing ``user`` table for the 2FA and OAuth columns.

    Fresh databases get these from ``create_all``; this is the only hand-migration
    needed for databases created by ``create_all`` before Alembic existed. The
    table name is quoted because ``user`` is a reserved word in Postgres. Only
    run when the Alembic upgrade did not succeed (see :func:`init_db`); Alembic
    migrations 0001-0003 already add every column here. Called under
    :func:`init_db_safe`, so a failure is logged, never fatal."""
    from sqlalchemy import inspect, text

    cols = {c["name"] for c in inspect(engine).get_columns("user")}
    # Postgres rejects ``DEFAULT 0`` on a BOOLEAN; SQLite has no FALSE literal
    # on older builds, so pick per dialect.
    false_literal = "FALSE" if engine.dialect.name == "postgresql" else "0"
    with engine.begin() as conn:
        if "totp_secret" not in cols:
            conn.execute(text('ALTER TABLE "user" ADD COLUMN totp_secret VARCHAR'))
        if "totp_enabled" not in cols:
            conn.execute(
                text(
                    'ALTER TABLE "user" ADD COLUMN totp_enabled '
                    f"BOOLEAN NOT NULL DEFAULT {false_literal}"
                )
            )
        if "auth_provider" not in cols:
            conn.execute(
                text(
                    'ALTER TABLE "user" ADD COLUMN auth_provider '
                    "VARCHAR NOT NULL DEFAULT 'local'"
                )
            )
        if "google_sub" not in cols:
            conn.execute(text('ALTER TABLE "user" ADD COLUMN google_sub VARCHAR'))


# --- Reports (T1.1/Alembic) --------------------------------------------------
def _run_alembic_upgrade() -> bool:
    """Best-effort ``alembic upgrade head``. Returns True on success.

    Looks up ``alembic.ini`` at the repo root and applies migrations to the
    engine's URL. Returns False (never raises) if Alembic isn't installed, the
    ini/scripts are missing, or the migration fails — callers then fall back to
    the idempotent ``create_all`` + ``_ensure_user_totp_columns`` path so boot
    and offline tests are unaffected.
    """
    try:
        from alembic import command
        from alembic.config import Config
    except Exception as exc:  # noqa: BLE001 - Alembic optional at runtime
        logger.info("alembic unavailable; skipping migrations: %s", exc)
        return False
    ini_path = _REPO_ROOT / "alembic.ini"
    if not ini_path.exists():
        logger.info("alembic.ini not found at %s; skipping migrations", ini_path)
        return False
    try:
        cfg = Config(str(ini_path))
        cfg.set_main_option("script_location", str(_REPO_ROOT / "alembic"))
        command.upgrade(cfg, "head")
        return True
    except Exception as exc:  # noqa: BLE001 - fall back to create_all below
        logger.warning("alembic upgrade head failed; falling back: %s", exc)
        return False


def init_db() -> None:
    """Create all tables. Raises on failure.

    Prefers ``alembic upgrade head``; if Alembic is unavailable or the migration
    fails, falls back to the idempotent ``create_all`` + column-ensure so the
    schema is always present (and so offline tests / missing-ini still boot).
    """
    from app.services import (  # noqa: F401  (register models)
        amendment_model,
        application_model,
        dbmodel,
        report_model,
    )

    if not _run_alembic_upgrade():
        # Legacy/offline path: create missing tables, then patch old tables that
        # predate the migrations. After a successful upgrade the schema is at
        # head, so the hand-written ALTERs are skipped.
        Base.metadata.create_all(bind=engine)
        _ensure_user_totp_columns()
        _ensure_report_verification_column()
        _ensure_application_checklist_columns()


def init_db_safe() -> bool:
    """Best-effort :func:`init_db` that never raises.

    Returns True on success, False on failure. Used at app startup so a missing
    or unreachable database never breaks the RAG boot (the RAG path does not use
    the DB). Failures are logged, not propagated.
    """
    try:
        init_db()
    except Exception as exc:  # noqa: BLE001 - deliberately swallow for RAG boot
        logger.warning("init_db skipped (database unavailable): %s", exc)
        return False
    return True


if __name__ == "__main__":
    init_db()
