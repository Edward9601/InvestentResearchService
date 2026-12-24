from __future__ import annotations

import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
from collections.abc import Buffer, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import NoReturn
from urllib.parse import quote

import psycopg
import pytest
from moto import mock_aws
from psycopg import sql

from tests.network_policy import is_test_destination_allowed

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS_DIRECTORY = REPOSITORY_ROOT / "migrations"
_ALLOWED_DATABASE_PORTS: set[int] = set()
type _SocketAddress = tuple[object, ...] | str | Buffer

_TEST_ROLE_GROUPS = {
    "worker": "market_data_worker",
    "reader": "research_reader",
    "migrator": "sec_facts_migrator",
}


@dataclass(frozen=True)
class IntegrationDatabase:
    """Connection details for one disposable local PostgreSQL cluster."""

    host: str
    port: int
    database: str
    admin_dsn: str = field(repr=False)
    role_dsns: Mapping[str, str] = field(repr=False)


@dataclass
class FakeClock:
    """A deterministic clock that tests can advance or reset."""

    initial_time: datetime = datetime(2025, 1, 1, tzinfo=UTC)
    _current_time: datetime = field(init=False)

    def __post_init__(self) -> None:
        if self.initial_time.tzinfo is None or self.initial_time.utcoffset() is None:
            raise ValueError("Fake clock times must be timezone-aware.")
        self._current_time = self.initial_time

    def now(self) -> datetime:
        """Return the current UTC test time."""
        return self._current_time

    def advance(self, amount: timedelta) -> datetime:
        """Move the test time by a specified duration."""
        self._current_time += amount
        return self._current_time

    def reset(self, at: datetime | None = None) -> datetime:
        """Reset the test time to its initial value or a supplied aware instant."""
        reset_time = self.initial_time if at is None else at
        if reset_time.tzinfo is None or reset_time.utcoffset() is None:
            raise ValueError("Fake clock times must be timezone-aware.")
        self._current_time = reset_time
        return self._current_time


@pytest.fixture
def clock() -> FakeClock:
    """Provide a fresh deterministic clock for each test."""
    return FakeClock()


_UNSAFE_AWS_ENVIRONMENT = (
    "AWS_PROFILE",
    "AWS_ROLE_ARN",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
    "AWS_SESSION_TOKEN",
    "AWS_SECURITY_TOKEN",
    "AWS_CA_BUNDLE",
)
_FAKE_AWS_ENVIRONMENT = {
    "AWS_ACCESS_KEY_ID": "test-access-key",
    "AWS_SECRET_ACCESS_KEY": "test-secret-key",
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_REGION": "us-east-1",
    "AWS_EC2_METADATA_DISABLED": "true",
    "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
    "AWS_CONFIG_FILE": os.devnull,
    "BOTO_CONFIG": os.devnull,
}


def _isolate_aws_environment() -> None:
    """Replace developer AWS settings with fake ones for the whole test process."""
    for key in tuple(os.environ):
        if key in _UNSAFE_AWS_ENVIRONMENT or key.startswith("AWS_ENDPOINT_URL"):
            del os.environ[key]
    os.environ.update(_FAKE_AWS_ENVIRONMENT)


# Handler modules create boto3 clients at import time (Lambda connection reuse), which
# happens during collection, before any fixture runs. Isolating here prevents those
# clients from resolving a developer's real profile or credential provider.
_isolate_aws_environment()


@pytest.fixture(autouse=True)
def mocked_aws_services(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Use fake credentials and moto so test AWS calls cannot reach an account."""
    for key in tuple(os.environ):
        if key in _UNSAFE_AWS_ENVIRONMENT or key.startswith("AWS_ENDPOINT_URL"):
            monkeypatch.delenv(key, raising=False)
    for key, value in _FAKE_AWS_ENVIRONMENT.items():
        monkeypatch.setenv(key, value)

    with mock_aws():
        yield


@pytest.fixture(autouse=True)
def blocked_network(
    request: pytest.FixtureRequest,
    mocked_aws_services: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Block sockets except connections to the active disposable database port."""
    # Set up Moto before blocking sockets; pytest injects the fixture by name.
    del mocked_aws_services
    socket_type = socket.socket
    original_connect = socket_type.connect
    original_connect_ex = socket_type.connect_ex
    original_getaddrinfo = socket.getaddrinfo
    original_sendto = socket_type.sendto
    integration_ports = (
        _ALLOWED_DATABASE_PORTS
        if request.node.get_closest_marker("integration") is not None
        else set()
    )

    def check_destination(address: object) -> None:
        if not is_test_destination_allowed(address, integration_ports):
            raise AssertionError(
                "Tests may connect only to an explicitly provisioned loopback PostgreSQL port."
            )

    def guarded_connect(sock: socket.socket, address: _SocketAddress) -> None:
        check_destination(address)
        original_connect(sock, address)

    def guarded_connect_ex(sock: socket.socket, address: _SocketAddress) -> int:
        check_destination(address)
        return original_connect_ex(sock, address)

    def guarded_getaddrinfo(
        host: str | None,
        port: str | int | None,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> Sequence[tuple[object, ...]]:
        check_destination((host, port))
        return original_getaddrinfo(host, port, family, type, proto, flags)

    def deny_name_resolution(*args: object, **kwargs: object) -> NoReturn:
        del args, kwargs
        raise AssertionError("Tests may not perform hostname resolution.")

    def local_test_hostname() -> str:
        return "localhost"

    monkeypatch.setattr(socket, "getfqdn", local_test_hostname)

    def guarded_sendto(
        sock: socket.socket,
        data: Buffer,
        address_or_flags: _SocketAddress | int | None = None,
        address: _SocketAddress | None = None,
        /,
    ) -> int:
        if address_or_flags is None:
            raise AssertionError("Unconnected socket sends are disabled in tests.")
        if address is None:
            check_destination(address_or_flags)
            if isinstance(address_or_flags, int):
                raise TypeError("sendto requires a destination address.")
            return original_sendto(sock, data, address_or_flags)
        check_destination(address)
        if not isinstance(address_or_flags, int):
            raise TypeError("sendto flags must be an integer.")
        return original_sendto(sock, data, address_or_flags, address)

    if request.node.get_closest_marker("integration") is None:

        def deny_socket_use(*args: object, **kwargs: object) -> NoReturn:
            del args, kwargs
            raise AssertionError("Unit tests must not create or use sockets.")

        for method in (
            "accept",
            "bind",
            "connect",
            "connect_ex",
            "listen",
            "recv",
            "recv_into",
            "recvfrom",
            "recvfrom_into",
            "send",
            "sendall",
            "sendto",
            "shutdown",
        ):
            monkeypatch.setattr(socket_type, method, deny_socket_use)
        monkeypatch.setattr(socket, "socket", deny_socket_use)
        monkeypatch.setattr(socket, "socketpair", deny_socket_use)
        monkeypatch.setattr(socket, "fromfd", deny_socket_use)
        monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
        for resolver in ("gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            monkeypatch.setattr(socket, resolver, deny_name_resolution)
        return

    monkeypatch.setattr(socket_type, "connect", guarded_connect)
    monkeypatch.setattr(socket_type, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
    monkeypatch.setattr(socket_type, "sendto", guarded_sendto)
    for resolver in ("gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
        monkeypatch.setattr(socket, resolver, deny_name_resolution)


@pytest.fixture(scope="session")
def integration_database(tmp_path_factory: pytest.TempPathFactory) -> Iterator[IntegrationDatabase]:
    """Start an isolated loopback PostgreSQL server, migrate it, and remove it afterward."""
    initdb, pg_ctl, postgres = _postgres_binaries()
    _check_postgres_major(postgres)
    data_directory = tmp_path_factory.mktemp("market-data-postgres")
    database_user = "research_test_admin"
    database_name = "postgres"
    password = secrets.token_urlsafe(24)
    password_file = data_directory / "initdb-password"
    descriptor = os.open(password_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(f"{password}\n")

    host = "127.0.0.1"
    port = _available_loopback_port()
    started = False
    try:
        _run_postgres_command(
            [
                str(initdb),
                "-D",
                str(data_directory / "data"),
                "-U",
                database_user,
                "--pwfile",
                str(password_file),
                "--auth-host=scram-sha-256",
                "--auth-local=trust",
            ],
            "initialize disposable PostgreSQL",
        )
        password_file.unlink()
        server_options = shlex.join(
            [
                "-h",
                host,
                "-p",
                str(port),
                "-c",
                f"listen_addresses={host}",
                "-c",
                "unix_socket_directories=",
            ]
        )
        _run_postgres_command(
            [
                str(pg_ctl),
                "-D",
                str(data_directory / "data"),
                "-l",
                str(data_directory / "postgres.log"),
                "-o",
                server_options,
                "-w",
                "start",
            ],
            "start disposable PostgreSQL",
            output_file=data_directory / "pg_ctl.log" if os.name == "nt" else None,
        )
        started = True
        _ALLOWED_DATABASE_PORTS.add(port)
        admin_dsn = _postgres_dsn(database_user, password, host, port, database_name)
        migrations_applied = _apply_migrations(admin_dsn)
        role_dsns = _create_test_role_dsns(
            admin_dsn,
            host,
            port,
            database_name,
            migrations_applied,
        )
        yield IntegrationDatabase(
            host=host,
            port=port,
            database=database_name,
            admin_dsn=admin_dsn,
            role_dsns=MappingProxyType(role_dsns),
        )
    finally:
        _ALLOWED_DATABASE_PORTS.discard(port)
        if password_file.exists():
            password_file.unlink()
        if started:
            _run_postgres_command(
                [
                    str(pg_ctl),
                    "-D",
                    str(data_directory / "data"),
                    "-m",
                    "fast",
                    "-w",
                    "stop",
                ],
                "stop disposable PostgreSQL",
            )


def _postgres_binaries() -> tuple[Path, Path, Path]:
    pg_config = shutil.which("pg_config")
    if pg_config is None:
        pytest.fail("PostgreSQL development binaries are required for integration tests.")
    result = subprocess.run(
        [pg_config, "--bindir"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Unable to locate PostgreSQL server binaries: {result.stderr.strip()}")

    binary_directory = Path(result.stdout.strip())
    suffix = ".exe" if os.name == "nt" else ""
    binaries = (
        binary_directory / f"initdb{suffix}",
        binary_directory / f"pg_ctl{suffix}",
        binary_directory / f"postgres{suffix}",
    )
    missing = [str(path) for path in binaries if not path.is_file()]
    if missing:
        pytest.fail(f"Missing PostgreSQL server binaries: {', '.join(missing)}")
    return binaries


def _check_postgres_major(postgres: Path) -> None:
    expected_major = os.environ.get("RESEARCH_TEST_POSTGRES_MAJOR")
    if expected_major is None:
        return

    result = subprocess.run(
        [str(postgres), "--version"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Unable to read PostgreSQL version: {result.stderr.strip()}")
    version_match = re.search(r"PostgreSQL\)\s+(\d+)", result.stdout)
    actual_major = version_match.group(1) if version_match else None
    if actual_major != expected_major:
        raise RuntimeError(
            f"PostgreSQL major {actual_major or 'unknown'} does not match "
            f"RESEARCH_TEST_POSTGRES_MAJOR={expected_major}."
        )


def _available_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server_socket:
        server_socket.bind(("127.0.0.1", 0))
        return int(server_socket.getsockname()[1])


def _postgres_dsn(user: str, password: str, host: str, port: int, database: str) -> str:
    return (
        f"postgresql://{quote(user, safe='')}:{quote(password, safe='')}"
        f"@{host}:{port}/{quote(database, safe='')}"
    )


def _run_postgres_command(
    command: list[str], operation: str, *, output_file: Path | None = None
) -> None:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    if output_file is not None:
        # The Windows server can inherit pg_ctl's output handles; pipes would wait for shutdown.
        with output_file.open("w", encoding="utf-8") as output:
            result = subprocess.run(
                command, check=False, stdout=output, stderr=subprocess.STDOUT, env=environment
            )
        if result.returncode != 0:
            details = output_file.read_text(encoding="utf-8", errors="replace").strip()
            raise RuntimeError(f"Could not {operation}: {details}")
        return
    result = subprocess.run(command, check=False, capture_output=True, text=True, env=environment)
    if result.returncode != 0:
        details = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"Could not {operation}: {details}")


def _apply_migrations(admin_dsn: str) -> bool:
    if not MIGRATIONS_DIRECTORY.is_dir():
        return False

    from yoyo import get_backend, read_migrations

    migrations = read_migrations(str(MIGRATIONS_DIRECTORY))
    if not migrations:
        return False

    yoyo_dsn = admin_dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    backend = get_backend(yoyo_dsn)
    try:
        with backend.lock():
            backend.apply_migrations(backend.to_apply(migrations))
    finally:
        backend.connection.close()
    return True


def _create_test_role_dsns(
    admin_dsn: str,
    host: str,
    port: int,
    database: str,
    migrations_applied: bool,
) -> dict[str, str]:
    if not migrations_applied:
        return {}

    with psycopg.connect(admin_dsn, autocommit=True) as connection:
        rows = connection.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
            (list(_TEST_ROLE_GROUPS.values()),),
        ).fetchall()
        existing_roles = {row[0] for row in rows}
        missing_roles = set(_TEST_ROLE_GROUPS.values()) - existing_roles
        if missing_roles:
            raise RuntimeError(
                "Migrations did not create required database roles: "
                + ", ".join(sorted(missing_roles))
            )

        role_dsns: dict[str, str] = {}
        for principal, group_role in _TEST_ROLE_GROUPS.items():
            login_role = f"test_{principal}"
            password = secrets.token_urlsafe(24)
            connection.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(login_role),
                    sql.Literal(password),
                )
            )
            connection.execute(
                sql.SQL("GRANT {} TO {}").format(
                    sql.Identifier(group_role),
                    sql.Identifier(login_role),
                )
            )
            role_dsns[principal] = _postgres_dsn(login_role, password, host, port, database)
    return role_dsns
