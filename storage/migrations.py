"""Прогон Alembic-миграций программно (из build_dispatcher / CI)."""
from pathlib import Path

from alembic import command
from alembic.config import Config

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"


def upgrade(db_path: str | Path) -> None:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(ALEMBIC_INI.parent / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{Path(db_path).resolve().as_posix()}".replace("%", "%%"))
    command.upgrade(cfg, "head")
