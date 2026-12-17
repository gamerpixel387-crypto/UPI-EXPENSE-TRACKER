"""The database's structure, one numbered step at a time. See "Changing the database" in the README."""

from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine


def config(url: str | None = None) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent).replace("%", "%%"))
    if url:
        cfg.attributes["url"] = url
    return cfg


def require_latest(engine: Engine) -> None:
    """Refuse to run on a database of another version, rather than fail later on somebody's payment."""
    latest = set(ScriptDirectory.from_config(config()).get_heads())
    with engine.connect() as connection:
        found = set(MigrationContext.configure(connection).get_current_heads())
    if found != latest:
        raise RuntimeError(
            f"The database is at version {', '.join(sorted(found)) or 'none'}, but this server needs "
            f"{', '.join(sorted(latest))}. Back it up, then run: alembic upgrade head")
