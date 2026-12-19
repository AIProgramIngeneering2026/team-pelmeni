"""Прогон Alembic-миграций программно (из build_dispatcher / CI)."""
import os
from pathlib import Path

from alembic import command
from alembic.config import Config

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"


def _url(db_path: str | Path | None) -> str:
    env = os.environ.get("ROOMBOOK_DB_URL")
    if env:
        return env
    path = Path(db_path or os.environ.get("ROOMBOOK_DB", "roombook.sqlite3"))
    return f"sqlite:///{path.resolve().as_posix()}".replace("%", "%%")


def upgrade(db_path: str | Path | None = None) -> None:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(ALEMBIC_INI.parent / "alembic"))
    cfg.set_main_option("sqlalchemy.url", _url(db_path))
    command.upgrade(cfg, "head")
