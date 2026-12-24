"""Role-scoped PostgreSQL connections and exact SSM credential resolution."""

from __future__ import annotations

import math
import random
import socket
import ssl
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, TypedDict, Unpack

import psycopg
from psycopg.abc import ConnParam
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row

from research_engine.core.config import (
    EnvironmentVariable,
    Settings,
    get_settings,
)

# Retry known connection failures and server restarts, not every database error.
_TRANSIENT_SQLSTATES = frozenset({"08003", "08006", "57P01"})

# Share connection settings without reading another role's credential reference.
_COMMON_DATABASE_SETTINGS = (
    EnvironmentVariable.SEC_FACTS_DATABASE_NAME,
    EnvironmentVariable.SEC_FACTS_CONNECT_TIMEOUT_SECONDS,
    EnvironmentVariable.SEC_FACTS_STATEMENT_TIMEOUT_MS,
    EnvironmentVariable.SEC_FACTS_CONNECT_MAX_ATTEMPTS,
    EnvironmentVariable.SEC_FACTS_RETRY_BASE_DELAY_SECONDS,
    EnvironmentVariable.SEC_FACTS_RETRY_MAX_DELAY_SECONDS,
)
_ROLE_SETTINGS: Mapping[DatabaseRole, tuple[EnvironmentVariable, ...]]


class DatabaseRole(StrEnum):
    """Runtime database identity; migrations use a separate direct endpoint."""

    WORKER = "worker"
    READER = "reader"


_ROLE_SETTINGS = {
    DatabaseRole.WORKER: (
        EnvironmentVariable.SEC_FACTS_WORKER_USERNAME,
        EnvironmentVariable.SEC_FACTS_WORKER_CREDENTIAL_PARAMETER,
    ),
    DatabaseRole.READER: (
        EnvironmentVariable.SEC_FACTS_READER_USERNAME,
        EnvironmentVariable.SEC_FACTS_READER_CREDENTIAL_PARAMETER,
    ),
}


class GetParameterRequest(TypedDict):
    """Exact keyword names required by boto3's SSM GetParameter operation."""

    Name: str
    WithDecryption: bool


class ParameterStore(Protocol):
    """The one-parameter SSM operation used to resolve a role credential."""

    # Unpack lets the type checker validate boto3's exact keyword names and value types.
    def get_parameter(self, **request: Unpack[GetParameterRequest]) -> Mapping[str, object]: ...


class ConnectionFactory(Protocol):
    """Open one bounded transaction-scoped PostgreSQL connection."""

    def connection(self) -> AbstractContextManager[psycopg.Connection[DictRow]]:
        """Yield one connection and always close it after the operation."""
        ...


class _Connect(Protocol):
    def __call__(self, **kwargs: ConnParam) -> psycopg.Connection[DictRow]: ...


def _connect_dict_rows(**kwargs: ConnParam) -> psycopg.Connection[DictRow]:
    # Let Psycopg quote connection values and give adapters rows keyed by column name.
    return psycopg.Connection[DictRow].connect(
        make_conninfo("", **kwargs), row_factory=dict_row, autocommit=False
    )


class DatabaseConfigurationError(ValueError):
    """Raised when non-secret database connection configuration is incomplete."""


class CredentialResolutionError(RuntimeError):
    """Raised when an exact SSM response is not a usable SecureString."""


@dataclass(frozen=True)
class DatabaseEndpoint:
    """Non-secret PostgreSQL endpoint and timeout settings for one role."""

    host: str
    database: str
    username: str
    credential_parameter_name: str
    connect_timeout_seconds: int = 15
    statement_timeout_ms: int = 30_000
    max_connect_attempts: int = 3
    retry_base_delay_seconds: float = 0.1
    retry_max_delay_seconds: float = 1.0

    def __post_init__(self) -> None:
        if not self.host or "://" in self.host or any(ch.isspace() for ch in self.host):
            raise DatabaseConfigurationError("database host must be a hostname")
        if not self.database or not self.username:
            raise DatabaseConfigurationError("database name and username are required")
        # Reject padded references rather than silently requesting a different parameter.
        if (
            not self.credential_parameter_name
            or self.credential_parameter_name.strip() != self.credential_parameter_name
        ):
            raise DatabaseConfigurationError("credential parameter name is invalid")
        if not 1 <= self.connect_timeout_seconds <= 30:
            raise DatabaseConfigurationError("database connect timeout must be between 1 and 30")
        if not 1 <= self.statement_timeout_ms <= 300_000:
            raise DatabaseConfigurationError(
                "database statement timeout must be between 1 and 300000"
            )
        if not 1 <= self.max_connect_attempts <= 5:
            raise DatabaseConfigurationError("database connection attempts must be between 1 and 5")
        # Non-finite values cannot serve as retry delay bounds.
        if (
            not math.isfinite(self.retry_base_delay_seconds)
            or not math.isfinite(self.retry_max_delay_seconds)
            or self.retry_base_delay_seconds <= 0
            or self.retry_max_delay_seconds <= 0
        ):
            raise DatabaseConfigurationError("database retry delays must be positive")
        if self.retry_base_delay_seconds > self.retry_max_delay_seconds:
            raise DatabaseConfigurationError("database retry delay bounds are inconsistent")


def load_database_endpoint(
    role: DatabaseRole,
    *,
    settings: Settings | None = None,
) -> DatabaseEndpoint:
    """
    Load only the selected runtime role's endpoint and credential reference.
    param: role: The runtime role for which to load the database endpoint.
    param: settings: Optional settings object to use instead of environment variables.
    returns: A DatabaseEndpoint object configured for the specified role.
    """
    names = (
        EnvironmentVariable.SEC_FACTS_RUNTIME_HOST,
        *_COMMON_DATABASE_SETTINGS,
        *_ROLE_SETTINGS[role],
    )
    selected_settings = get_settings(environment_names=names) if settings is None else settings
    role_values = {
        DatabaseRole.WORKER: (
            selected_settings.sec_facts_worker_username,
            selected_settings.sec_facts_worker_credential_parameter,
        ),
        DatabaseRole.READER: (
            selected_settings.sec_facts_reader_username,
            selected_settings.sec_facts_reader_credential_parameter,
        ),
    }[role]
    # Report missing variable names together without including configuration values.
    missing: list[str] = []
    host = selected_settings.sec_facts_runtime_host
    database = selected_settings.sec_facts_database_name
    username, parameter_name = role_values
    if not host:
        missing.append(EnvironmentVariable.SEC_FACTS_RUNTIME_HOST.value)
    if not database:
        missing.append(EnvironmentVariable.SEC_FACTS_DATABASE_NAME.value)
    if not username:
        missing.append(_ROLE_SETTINGS[role][0].value)
    if not parameter_name:
        missing.append(_ROLE_SETTINGS[role][1].value)
    if missing:
        raise DatabaseConfigurationError("missing database configuration: " + ", ".join(missing))
    # The missing-field check guarantees these values; narrow their types for the constructor.
    assert host is not None and database is not None
    assert username is not None and parameter_name is not None
    return DatabaseEndpoint(
        host=host,
        database=database,
        username=username,
        credential_parameter_name=parameter_name,
        connect_timeout_seconds=selected_settings.sec_facts_connect_timeout_seconds,
        statement_timeout_ms=selected_settings.sec_facts_statement_timeout_ms,
        max_connect_attempts=selected_settings.sec_facts_connect_max_attempts,
        retry_base_delay_seconds=selected_settings.sec_facts_retry_base_delay_seconds,
        retry_max_delay_seconds=selected_settings.sec_facts_retry_max_delay_seconds,
    )


def load_migration_endpoint(*, settings: Settings | None = None) -> DatabaseEndpoint:
    """
    Load the separate direct TLS endpoint and migrator-only SSM reference.

    param: settings: Optional settings object to use instead of environment variables.
    returns: A DatabaseEndpoint object configured for the migration role.
    """
    # Migrations use the direct host and never fall back to a runtime login.
    names = (
        EnvironmentVariable.SEC_FACTS_MIGRATION_HOST,
        *_COMMON_DATABASE_SETTINGS,
        EnvironmentVariable.SEC_FACTS_MIGRATOR_USERNAME,
        EnvironmentVariable.SEC_FACTS_MIGRATOR_CREDENTIAL_PARAMETER,
    )
    selected_settings = get_settings(environment_names=names) if settings is None else settings
    host = selected_settings.sec_facts_migration_host
    username = selected_settings.sec_facts_migrator_username
    parameter_name = selected_settings.sec_facts_migrator_credential_parameter
    database = selected_settings.sec_facts_database_name
    missing = [
        name
        for value, name in (
            (host, EnvironmentVariable.SEC_FACTS_MIGRATION_HOST.value),
            (database, EnvironmentVariable.SEC_FACTS_DATABASE_NAME.value),
            (username, EnvironmentVariable.SEC_FACTS_MIGRATOR_USERNAME.value),
            (
                parameter_name,
                EnvironmentVariable.SEC_FACTS_MIGRATOR_CREDENTIAL_PARAMETER.value,
            ),
        )
        if not value
    ]
    if missing:
        raise DatabaseConfigurationError(
            "missing migration database configuration: " + ", ".join(missing)
        )
    assert host is not None and database is not None
    assert username is not None and parameter_name is not None
    return DatabaseEndpoint(
        host=host,
        database=database,
        username=username,
        credential_parameter_name=parameter_name,
        connect_timeout_seconds=selected_settings.sec_facts_connect_timeout_seconds,
        statement_timeout_ms=selected_settings.sec_facts_statement_timeout_ms,
        max_connect_attempts=selected_settings.sec_facts_connect_max_attempts,
        retry_base_delay_seconds=selected_settings.sec_facts_retry_base_delay_seconds,
        retry_max_delay_seconds=selected_settings.sec_facts_retry_max_delay_seconds,
    )


def resolve_secure_string(
    parameter_store: ParameterStore,
    parameter_name: str,
) -> str:
    """
    Read one exact SSM parameter and reject name/type/value mismatches.

    param: parameter_store: The ParameterStore client to use for retrieval.
    param: parameter_name: The name of the SSM parameter to read.
    returns: The decrypted value of the specified SSM parameter.
    """
    response = parameter_store.get_parameter(Name=parameter_name, WithDecryption=True)
    parameter = response.get("Parameter")
    if not isinstance(parameter, Mapping):
        raise CredentialResolutionError("SSM did not return the configured credential")
    # The configured reference can be a name or an ARN; verify it before using the value.
    if (
        parameter.get("Name") != parameter_name and parameter.get("ARN") != parameter_name
    ) or parameter.get("Type") != "SecureString":
        raise CredentialResolutionError("SSM returned an unexpected credential parameter")
    value = parameter.get("Value")
    if not isinstance(value, str) or not value:
        raise CredentialResolutionError("SSM credential parameter has no value")
    return value


def is_transient_connection_error(error: BaseException) -> bool:
    """
    Classify only known transient connection failures for bounded retries.

    param: error: The exception to classify.
    returns: True if the error is considered transient, False otherwise.
    """
    if isinstance(error, psycopg.Error) and error.sqlstate in _TRANSIENT_SQLSTATES:
        return True
    # Check wrapped network errors without relying on driver message text.
    current: BaseException | None = error
    while current is not None:
        if isinstance(current, ssl.SSLError):
            return False
        if isinstance(current, (TimeoutError, ConnectionError, socket.gaierror)):
            return True
        current = current.__cause__
    return False


class PostgresConnectionFactory:
    """Create one role-bound, hostname-verified runtime connection per operation."""

    def __init__(
        self,
        endpoint: DatabaseEndpoint,
        role: DatabaseRole,
        parameter_store: ParameterStore,
        *,
        connect: _Connect = _connect_dict_rows,
        sleep: Callable[[float], None] = time.sleep,
        uniform: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._endpoint = endpoint
        self._role = role
        self._parameter_store = parameter_store
        self._connect = connect
        self._sleep = sleep
        self._uniform = uniform

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[DictRow]]:
        """Yield a bounded transaction; rollback on failure and always close."""
        # Fetch the password per operation so credential rotation is picked up without a restart.
        password = resolve_secure_string(
            self._parameter_store,
            self._endpoint.credential_parameter_name,
        )
        connection = self._connect_with_retry(password)
        try:
            with connection.transaction():
                if self._role is DatabaseRole.READER:
                    # Keep all reads for one lookup on the same snapshot and prevent writes.
                    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                # Apply the timeout only to this transaction so it cannot leak through the pool.
                connection.execute(
                    "SELECT set_config('statement_timeout', %s, true)",
                    (f"{self._endpoint.statement_timeout_ms}ms",),
                )
                yield connection
        finally:
            connection.close()

    def _connect_with_retry(self, password: str) -> psycopg.Connection[DictRow]:
        # Retry connection setup only; replaying work could duplicate a committed write.
        for attempt in range(self._endpoint.max_connect_attempts):
            try:
                return self._connect(
                    host=self._endpoint.host,
                    port=5432,
                    dbname=self._endpoint.database,
                    user=self._endpoint.username,
                    password=password,
                    sslmode="verify-full",  # Check both the certificate chain and hostname.
                    connect_timeout=self._endpoint.connect_timeout_seconds,
                )
            except psycopg.Error as error:
                if (
                    attempt + 1 >= self._endpoint.max_connect_attempts
                    or not is_transient_connection_error(error)
                ):
                    raise
                delay_ceiling = min(
                    self._endpoint.retry_max_delay_seconds,
                    self._endpoint.retry_base_delay_seconds * (2**attempt),
                )
                # Jitter keeps concurrent callers from retrying in lockstep.
                self._sleep(self._uniform(0, delay_ceiling))
        raise AssertionError("bounded connection retry loop completed unexpectedly")


class DirectMigrationConnectionFactory:
    """Open and close a migrator connection using the separate direct endpoint."""

    def __init__(
        self,
        endpoint: DatabaseEndpoint,
        parameter_store: ParameterStore,
        *,
        connect: _Connect = _connect_dict_rows,
    ) -> None:
        self._endpoint = endpoint
        self._parameter_store = parameter_store
        self._connect = connect

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[DictRow]]:
        """Yield one hostname-verified direct connection and always close it."""
        password = resolve_secure_string(
            self._parameter_store,
            self._endpoint.credential_parameter_name,
        )
        connection = self._connect(
            host=self._endpoint.host,
            port=5432,
            dbname=self._endpoint.database,
            user=self._endpoint.username,
            password=password,
            sslmode="verify-full",
            connect_timeout=self._endpoint.connect_timeout_seconds,
            # A direct connection can keep this timeout across migration transactions.
            options=f"-c statement_timeout={self._endpoint.statement_timeout_ms}",
        )
        try:
            yield connection
        finally:
            connection.close()
