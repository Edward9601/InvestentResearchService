from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import Any, Unpack, cast

import psycopg
import pytest

from research_engine.core.config import Settings
from research_engine.core.database import (
    ConnectionFactory,
    CredentialResolutionError,
    DatabaseRole,
    DirectMigrationConnectionFactory,
    GetParameterRequest,
    PostgresConnectionFactory,
    is_transient_connection_error,
    load_database_endpoint,
    load_migration_endpoint,
    resolve_secure_string,
)


class FakeParameterStore:
    def __init__(self, response: Mapping[str, object] | None = None) -> None:
        self.response = response or {
            "Parameter": {
                "Name": "/research-engine/sec-facts/worker",
                "Type": "SecureString",
                "Value": "not-a-real-password",
            }
        }
        self.requests: list[tuple[str, bool]] = []

    def get_parameter(self, **request: Unpack[GetParameterRequest]) -> Mapping[str, object]:
        self.requests.append((request["Name"], request["WithDecryption"]))
        return self.response


class FakeConnection:
    def __init__(self) -> None:
        self.closed = False
        self.statements: list[tuple[str, tuple[object, ...]]] = []

    @contextmanager
    def transaction(self) -> Generator[None]:
        yield

    def execute(
        self,
        query: str,
        params: tuple[object, ...] = (),
    ) -> FakeConnection:
        self.statements.append((query, params))
        return self

    def close(self) -> None:
        self.closed = True


def _settings() -> Settings:
    return Settings(
        sec_facts_runtime_host="ep-example-pooler.neon.tech",
        sec_facts_migration_host="ep-example.neon.tech",
        sec_facts_database_name="research",
        sec_facts_worker_username="worker_role",
        sec_facts_worker_credential_parameter="/research-engine/sec-facts/worker",
        sec_facts_reader_username="reader_role",
        sec_facts_reader_credential_parameter="/research-engine/sec-facts/reader",
        sec_facts_migrator_username="migrator_role",
        sec_facts_migrator_credential_parameter="/research-engine/sec-facts/migrator",
    )


def _maximum_delay(minimum: float, maximum: float) -> float:
    del minimum
    return maximum


def _factory(
    *,
    role: DatabaseRole = DatabaseRole.WORKER,
    connection: FakeConnection | None = None,
    connect: Any = None,
) -> tuple[PostgresConnectionFactory, FakeParameterStore, FakeConnection]:
    parameter_store = FakeParameterStore(
        {
            "Parameter": {
                "Name": f"/research-engine/sec-facts/{role.value}",
                "Type": "SecureString",
                "Value": "not-a-real-password",
            }
        }
    )
    active_connection = connection or FakeConnection()

    def connect_fake(**kwargs: object) -> psycopg.Connection[dict[str, Any]]:
        del kwargs
        return cast(psycopg.Connection[dict[str, Any]], active_connection)

    selected_connect = connect_fake if connect is None else connect
    endpoint = load_database_endpoint(role, settings=_settings())
    return (
        PostgresConnectionFactory(
            endpoint,
            role,
            parameter_store,
            connect=selected_connect,
            sleep=lambda _: None,
            uniform=_maximum_delay,
        ),
        parameter_store,
        active_connection,
    )


@pytest.mark.parametrize(
    ("role", "username", "parameter_name"),
    [
        (
            DatabaseRole.WORKER,
            "worker_role",
            "/research-engine/sec-facts/worker",
        ),
        (
            DatabaseRole.READER,
            "reader_role",
            "/research-engine/sec-facts/reader",
        ),
    ],
)
def test_load_database_endpoint_selects_only_configured_role(
    role: DatabaseRole,
    username: str,
    parameter_name: str,
) -> None:
    endpoint = load_database_endpoint(role, settings=_settings())

    assert endpoint.host == "ep-example-pooler.neon.tech"
    assert endpoint.username == username
    assert endpoint.credential_parameter_name == parameter_name


def test_load_migration_endpoint_uses_direct_host_and_migrator_role() -> None:
    endpoint = load_migration_endpoint(settings=_settings())

    assert endpoint.host == "ep-example.neon.tech"
    assert endpoint.username == "migrator_role"
    assert endpoint.credential_parameter_name == "/research-engine/sec-facts/migrator"


def test_resolve_secure_string_requests_exact_name_with_decryption() -> None:
    parameter_store = FakeParameterStore()

    value = resolve_secure_string(
        parameter_store,
        "/research-engine/sec-facts/worker",
    )

    assert value == "not-a-real-password"
    assert parameter_store.requests == [("/research-engine/sec-facts/worker", True)]


@pytest.mark.parametrize(
    "parameter",
    [
        {"Name": "/wrong", "Type": "SecureString", "Value": "value"},
        {
            "Name": "/research-engine/sec-facts/worker",
            "Type": "String",
            "Value": "value",
        },
        {
            "Name": "/research-engine/sec-facts/worker",
            "Type": "SecureString",
            "Value": "",
        },
    ],
)
def test_resolve_secure_string_rejects_mismatched_response(
    parameter: Mapping[str, object],
) -> None:
    with pytest.raises(CredentialResolutionError):
        resolve_secure_string(
            FakeParameterStore({"Parameter": parameter}),
            "/research-engine/sec-facts/worker",
        )


def test_transient_connection_error_classification_is_narrow() -> None:
    try:
        raise psycopg.OperationalError("connection timeout") from TimeoutError()
    except psycopg.OperationalError as timeout_error:
        assert is_transient_connection_error(timeout_error)

    assert is_transient_connection_error(psycopg.errors.AdminShutdown("restart"))
    assert not is_transient_connection_error(psycopg.errors.InvalidPassword("credentials rejected"))
    assert not is_transient_connection_error(
        psycopg.OperationalError("TLS certificate verification failed")
    )


def test_connection_factory_uses_verified_tls_and_closes_on_success() -> None:
    connection = FakeConnection()
    seen: dict[str, object] = {}

    def connect_fake(**kwargs: object) -> psycopg.Connection[dict[str, Any]]:
        seen.update(kwargs)
        return cast(psycopg.Connection[dict[str, Any]], connection)

    factory, parameter_store, _ = _factory(connect=connect_fake)
    with factory.connection() as active:
        assert active is connection

    assert seen["host"] == "ep-example-pooler.neon.tech"
    assert seen["sslmode"] == "verify-full"
    assert seen["connect_timeout"] == 15
    assert parameter_store.requests == [("/research-engine/sec-facts/worker", True)]
    assert connection.closed


def test_connection_factory_closes_when_operation_fails() -> None:
    factory, _, connection = _factory()

    with pytest.raises(RuntimeError, match="operation failed"):
        with factory.connection():
            raise RuntimeError("operation failed")

    assert connection.closed


def test_reader_connection_uses_read_only_repeatable_read_transaction() -> None:
    factory, _, connection = _factory(role=DatabaseRole.READER)

    with factory.connection():
        pass

    assert connection.statements[0][0] == (
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    )
    assert connection.statements[1][1] == ("30000ms",)
    assert connection.closed


def test_connection_factory_retries_only_transient_connect_failures() -> None:
    connection = FakeConnection()
    attempts = 0
    delays: list[float] = []

    def connect_fake(**kwargs: object) -> psycopg.Connection[dict[str, Any]]:
        nonlocal attempts
        del kwargs
        attempts += 1
        if attempts == 1:
            raise psycopg.OperationalError("connection timeout") from TimeoutError()
        return cast(psycopg.Connection[dict[str, Any]], connection)

    parameter_store = FakeParameterStore()
    factory = PostgresConnectionFactory(
        load_database_endpoint(DatabaseRole.WORKER, settings=_settings()),
        DatabaseRole.WORKER,
        parameter_store,
        connect=connect_fake,
        sleep=delays.append,
        uniform=_maximum_delay,
    )
    with factory.connection():
        pass

    assert attempts == 2
    assert delays == [0.1]
    assert connection.closed


@pytest.mark.parametrize(
    ("error", "expected_attempts"),
    [(psycopg.errors.InvalidPassword, 1), (psycopg.errors.AdminShutdown, 3)],
)
def test_connection_factory_propagates_permanent_or_exhausted_failure(
    error: type[psycopg.Error], expected_attempts: int
) -> None:
    attempts = 0

    def fail_connect(**kwargs: object) -> psycopg.Connection[dict[str, Any]]:
        nonlocal attempts
        del kwargs
        attempts += 1
        raise error("connection failed")

    factory, _, _ = _factory(connect=fail_connect)
    with pytest.raises(error, match="connection failed"), factory.connection():
        pytest.fail("No connection should be yielded.")

    assert attempts == expected_attempts


def test_local_factory_can_replace_hosted_factory_without_credentials() -> None:
    connection = FakeConnection()

    class LocalFactory:
        @contextmanager
        def connection(self) -> Generator[psycopg.Connection[dict[str, Any]]]:
            try:
                yield cast(psycopg.Connection[dict[str, Any]], connection)
            finally:
                connection.close()

    def read_with(factory: ConnectionFactory) -> None:
        with factory.connection() as active_connection:
            active_connection.execute("SELECT 1")

    read_with(LocalFactory())
    assert connection.statements == [("SELECT 1", ())]
    assert connection.closed


def test_direct_migration_factory_uses_direct_host_and_closes_connection() -> None:
    connection = FakeConnection()
    seen: dict[str, object] = {}

    def connect_fake(**kwargs: object) -> psycopg.Connection[dict[str, Any]]:
        seen.update(kwargs)
        return cast(psycopg.Connection[dict[str, Any]], connection)

    parameter_store = FakeParameterStore(
        {
            "Parameter": {
                "Name": "/research-engine/sec-facts/migrator",
                "Type": "SecureString",
                "Value": "not-a-real-password",
            }
        }
    )
    factory = DirectMigrationConnectionFactory(
        load_migration_endpoint(settings=_settings()),
        parameter_store,
        connect=connect_fake,
    )
    with factory.connection():
        pass

    assert seen["host"] == "ep-example.neon.tech"
    assert seen["sslmode"] == "verify-full"
    assert seen["options"] == "-c statement_timeout=30000"
    assert connection.closed

    failed_connection = FakeConnection()

    def connect_for_failure(**kwargs: object) -> psycopg.Connection[dict[str, Any]]:
        del kwargs
        return cast(psycopg.Connection[dict[str, Any]], failed_connection)

    failing_factory = DirectMigrationConnectionFactory(
        load_migration_endpoint(settings=_settings()),
        parameter_store,
        connect=connect_for_failure,
    )
    with pytest.raises(RuntimeError, match="migration failed"), failing_factory.connection():
        raise RuntimeError("migration failed")
    assert failed_connection.closed
