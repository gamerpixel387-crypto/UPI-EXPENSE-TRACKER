"""Started by Alembic, for the `alembic` command and the tests."""

import logging

from alembic import context

import app.models  # noqa: F401  (registers the tables)
from app.config import get_settings
from app.db import Base, make_engine

if context.config.cmd_opts is not None:  # the command line, not a test
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    logging.getLogger("alembic").setLevel(logging.INFO)

url = context.config.attributes.get("url") or get_settings().database_url

if context.is_offline_mode():  # alembic upgrade head --sql: print it instead of running it
    context.configure(url=make_engine(url).url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = make_engine(url)
    with engine.connect() as connection:
        sqlite = connection.dialect.name == "sqlite"
        if sqlite:
            # SQLite changes a table by copying it and dropping the old one. With foreign keys
            # on, dropping "users" would delete everybody's payments by ON DELETE CASCADE.
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()
        context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=sqlite)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()
