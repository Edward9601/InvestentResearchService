from pathlib import Path

import psycopg
import pytest

from tests.conftest import (
    _TEST_ROLE_GROUPS,
    IntegrationDatabase,
    _apply_migrations,
    _create_test_role_dsns,
)


@pytest.mark.integration
def test_integration_database_is_loopback_and_disposable(
    integration_database: IntegrationDatabase,
) -> None:
    assert integration_database.host == "127.0.0.1"

    with psycopg.connect(integration_database.admin_dsn) as connection:
        assert connection.execute("SELECT 1").fetchone() == (1,)


@pytest.mark.integration
def test_yoyo_migrations_create_separate_test_role_connections(
    integration_database: IntegrationDatabase,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    migrations_directory = tmp_path / "migrations"
    migrations_directory.mkdir()
    roles = "\n".join(f"CREATE ROLE {role} NOLOGIN;" for role in _TEST_ROLE_GROUPS.values())
    (migrations_directory / "0001_roles.sql").write_text(
        f"-- migrate:up\n{roles}\n-- migrate:down\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("tests.conftest.MIGRATIONS_DIRECTORY", migrations_directory)

    assert _apply_migrations(integration_database.admin_dsn)
    role_dsns = _create_test_role_dsns(
        integration_database.admin_dsn,
        integration_database.host,
        integration_database.port,
        integration_database.database,
        migrations_applied=True,
    )

    assert set(role_dsns) == set(_TEST_ROLE_GROUPS)
    for principal, dsn in role_dsns.items():
        with psycopg.connect(dsn) as connection:
            assert connection.execute("SELECT current_user").fetchone() == (f"test_{principal}",)
