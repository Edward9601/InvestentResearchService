import psycopg
import pytest

from tests.conftest import IntegrationDatabase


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
) -> None:
    role_dsns = integration_database.role_dsns
    assert set(role_dsns) == {"worker", "reader", "migrator"}
    for principal, dsn in role_dsns.items():
        with psycopg.connect(dsn) as connection:
            assert connection.execute("SELECT current_user").fetchone() == (f"test_{principal}",)
