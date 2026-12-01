"""Scratch Postgres database for the integration modules.

Each module that uses `database_engine` gets krok_test dropped, recreated and migrated
from scratch (upgrade, full downgrade, upgrade); skipped when Postgres is not up.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

SERVER_URL = "postgresql+psycopg://krok:krok@localhost:5432"
MAINTENANCE_DATABASE = "krok"
TEST_DATABASE = "krok_test"
ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


@pytest.fixture(scope="module")
def database_engine() -> Iterator[Engine]:
    maintenance = create_engine(
        f"{SERVER_URL}/{MAINTENANCE_DATABASE}",
        isolation_level="AUTOCOMMIT",
        connect_args={"connect_timeout": 2},
    )
    try:
        with maintenance.connect() as connection:
            connection.execute(text(f"DROP DATABASE IF EXISTS {TEST_DATABASE} WITH (FORCE)"))
            connection.execute(text(f"CREATE DATABASE {TEST_DATABASE}"))
    except OperationalError:
        pytest.skip("Postgres at localhost:5432 is unreachable (make db-up)")
    finally:
        maintenance.dispose()

    test_url = f"{SERVER_URL}/{TEST_DATABASE}"
    alembic_config = Config(str(ALEMBIC_INI))
    alembic_config.set_main_option("sqlalchemy.url", test_url)
    command.upgrade(alembic_config, "head")
    # Down and up again so a broken downgrade is caught before it is needed.
    command.downgrade(alembic_config, "base")
    command.upgrade(alembic_config, "head")

    engine = create_engine(test_url)
    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(database_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=database_engine, expire_on_commit=False)
