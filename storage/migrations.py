"""Прогон Alembic-миграций программно (из build_dispatcher / CI)."""
import os
from pathlib import Path

from alembic import command
from alembic.config import Config

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"


def _url(db_path: str | Path | None) -> str:
    raw = str(db_path) if db_path is not None else (
        os.environ.get("ROOMBOOK_DB_URL") or os.environ.get("ROOMBOOK_DB", "roombook.sqlite3"))
    url = raw if "://" in raw else f"sqlite:///{Path(raw).resolve().as_posix()}"
    return url.replace("%", "%%")


def upgrade(db_path: str | Path | None = None) -> None:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(ALEMBIC_INI.parent / "alembic"))
    cfg.set_main_option("sqlalchemy.url", _url(db_path))
    command.upgrade(cfg, "head")
