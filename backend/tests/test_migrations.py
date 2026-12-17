import shutil
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app import main, migrations
from app.db import Base
from app.models import Transaction, User
from tests.conftest import NOW


def upgrade(engine, script_location=None):
    cfg = migrations.config(engine.url.render_as_string(hide_password=False))
    if script_location:
        cfg.set_main_option("script_location", str(script_location).replace("%", "%%"))
    command.upgrade(cfg, "head")


def rules(engine):
    """CHECK rules by table. Alembic's own comparison does not look at them."""
    inspector = inspect(engine)
    return {t: sorted((c["name"], c["sqltext"]) for c in inspector.get_check_constraints(t))
            for t in Base.metadata.tables}


def test_migrations_build_exactly_what_the_models_describe(empty_engine, engine):
    """Fails when models.py changes without a migration."""
    expected = rules(engine)
    if empty_engine.dialect.name == "postgresql":  # both fixtures use the one test database
        Base.metadata.drop_all(empty_engine)
    upgrade(empty_engine)
    with empty_engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
    assert rules(empty_engine) == expected and any(expected.values())


def test_running_it_again_changes_nothing(empty_engine):
    upgrade(empty_engine)
    with Session(empty_engine) as s:
        s.add(User(phone="+919123456789"))
        s.commit()
    upgrade(empty_engine)
    with Session(empty_engine) as s:
        assert s.scalars(select(User)).one().phone == "+919123456789"


def test_changing_the_users_table_keeps_everybodys_payments(empty_engine, tmp_path):
    """SQLite rebuilds the table, and dropping the old one must not cascade."""
    upgrade(empty_engine)
    with Session(empty_engine) as s:
        s.add(User(id=1, phone="+919123456789"))
        s.flush()
        s.add(Transaction(user_id=1, amount=10, type="DEBIT", source="MANUAL", timestamp=NOW))
        s.commit()
    latest = ScriptDirectory.from_config(migrations.config()).get_current_head()
    later = tmp_path / "migrations"
    shutil.copytree(Path(migrations.__file__).parent, later)
    (later / "versions" / "9999_test.py").write_text('''
import sqlalchemy as sa
from alembic import op
revision, down_revision = "9999", "{latest}"
def upgrade():
    with op.batch_alter_table("users") as t:
        t.alter_column("preferred_language", type_=sa.String(20), existing_nullable=False)
'''.replace("{latest}", latest))
    upgrade(empty_engine, later)
    assert {c["name"]: c["type"].length for c in inspect(empty_engine).get_columns("users")
            if c["name"] == "preferred_language"} == {"preferred_language": 20}
    with Session(empty_engine) as s:
        assert s.scalars(select(Transaction)).one().user_id == 1


def test_server_starts_only_on_the_right_version(empty_engine, monkeypatch):
    monkeypatch.setattr(main, "engine", empty_engine)
    with pytest.raises(RuntimeError, match="alembic upgrade head"), TestClient(main.app):
        pass
    upgrade(empty_engine)
    with TestClient(main.app) as client:
        assert client.get("/health").status_code == 200


def test_going_back_never_deletes_the_tables(empty_engine):
    upgrade(empty_engine)
    with pytest.raises(NotImplementedError, match="backup"):
        command.downgrade(migrations.config(empty_engine.url.render_as_string(hide_password=False)), "base")
    assert inspect(empty_engine).has_table("users")
